"""P1: a personal CLI login serves one person, and only when it is provably boxed in."""

import asyncio
import json
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.config import Settings
from rs3_workbench.db.connection import open_workspace
from rs3_workbench.llm.adapters import cli_subscription
from rs3_workbench.llm.adapters.cli_subscription import (
    LOGIN_VARIABLE,
    CLISubscriptionAdapter,
    parse_claude_json,
)
from rs3_workbench.llm.registry import ProfileDraft, ProviderRegistry
from rs3_workbench.llm.schemas import ChatMessage, TurnRequest
from tests.fakes import Client

RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Buy it from a shop.",
    "usage": {"input_tokens": 4, "output_tokens": 6},
}
FLAGS = " ".join(cli_subscription._REQUIRED_FLAGS)
PROMISE = "Managed hooks and plugins are disabled."


def help_saying(about_safe_mode: str, elsewhere: str = "Save the session") -> str:
    """The layout of a real ``--help``, with this in its entry for ``--safe-mode``."""
    return (
        f"Usage: claude [options]\n\nTakes {FLAGS}\n\nOptions:\n"
        f"  --resume [value]     {elsewhere}\n"
        "  --safe-mode          Start with all customizations (skills, plugins, hooks,\n"
        f"                       MCP servers) disabled. {about_safe_mode}\n"
        "                       Auth and permissions work normally.\n"
        "  --session-id <uuid>  Use a specific session ID\n"
    )


ISOLATED_HELP = help_saying(PROMISE)
# What the installed version says.
REAL_HELP = help_saying(
    "Admin-managed (policy)\n                       settings and the hooks of managed plugins "
    "still apply."
)


@pytest.fixture(autouse=True)
def login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LOGIN_VARIABLE, "test-login")
    monkeypatch.setattr(cli_subscription, "MANAGED_SETTINGS", ())


class FakeCli:
    """An executable standing in for the CLI. It logs every start except ``--help``."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "fake-claude"
        self.log = directory / "log"
        self.log.mkdir()
        self.write(f"echo '{json.dumps(RESULT)}'")

    def write(self, body: str, help_text: str = ISOLATED_HELP) -> None:
        self.path.write_text(
            f"#!/bin/sh\nif [ \"$1\" = --help ]; then echo '{help_text}'; exit 0; fi\n"
            f"touch {self.log}/ran\n{body}\n"
        )
        self.path.chmod(self.path.stat().st_mode | stat.S_IXUSR)

    @property
    def was_run(self) -> bool:
        return (self.log / "ran").exists()

    def adapter(self, **overrides: Any) -> CLISubscriptionAdapter:
        settings = {"cli": "claude", "is_allowed": True, "executable": str(self.path), **overrides}
        return CLISubscriptionAdapter(**settings)


@pytest.fixture
def cli(tmp_path: Path) -> FakeCli:
    directory = tmp_path / "cli"
    directory.mkdir()
    return FakeCli(directory)


def turn(**overrides: Any) -> TurnRequest:
    """A question from this computer, about the owner's own character."""
    values = {
        "messages": [ChatMessage(role="user", text="Hello")],
        "model": "",
        "is_local_request": True,
        "is_shared_context": False,
        **overrides,
    }
    return TurnRequest(**values)


# ------------------------------------------------------------------- refusing


@pytest.mark.parametrize(
    ("adapter", "request_", "reason"),
    [
        ({"is_allowed": False}, {}, "disabled"),
        ({}, {"is_local_request": False}, "this computer"),
        ({}, {"is_shared_context": True}, "in a group"),
        ({}, {"model": "--dangerously-skip-permissions"}, "model name"),
        ({"cli": "codex"}, {}, "codex"),
    ],
)
async def test_it_is_refused_without_being_started(
    cli: FakeCli, adapter: dict[str, Any], request_: dict[str, Any], reason: str
) -> None:
    response = await cli.adapter(**adapter).complete_turn(turn(**request_))
    assert response.stop_reason == "error"
    assert reason in (response.error or "")
    assert not cli.was_run


def test_a_request_counts_as_shared_until_shown_otherwise() -> None:
    request = TurnRequest(messages=[], model="")
    assert (request.is_shared_context, request.is_local_request) == (True, False)


@pytest.mark.parametrize(
    ("help_text", "reason"),
    [
        (REAL_HELP, "hooks"),
        (help_saying(""), "hooks"),  # says nothing either way
        (f"Options: {FLAGS}. {PROMISE}", "hooks"),  # which of them does that?
        (help_saying("", elsewhere=PROMISE), "hooks"),  # some other option does
        (help_saying(PROMISE, elsewhere="Managed plugins always load."), "hooks"),
        *(
            (help_saying(wording), "hooks")
            for wording in (
                "Managed hooks cannot be disabled.",
                "Managed hooks are not disabled.",
                "Managed hooks and plugins cannot be disabled.",
                "Managed hooks and plugins are not disabled.",
                "Managed hooks and plugins aren\u2019t disabled.",
                "Managed hooks and plugins can be disabled.",
                "Managed hooks and plugins are disabled unless required.",
                "Managed hooks and plugins are disabled, except on servers.",
                "Managed hooks and plugins are disabled by default.",
                "It is not true that managed hooks and plugins are disabled.",
                "Unmanaged hooks and plugins are disabled.",
                "Managed hooks are disabled.",  # and plugins?
                "Hooks and plugins are disabled.",  # and managed ones?
                f"{PROMISE} Managed MCP servers still run.",
                f"{PROMISE} Managed hooks cannot be disabled.",
                f"{PROMISE} Managed hooks are not disabled.",
                f"{PROMISE} Policy hooks run first.",
                f"{PROMISE} This does not cover SessionStart hooks.",
                f"{PROMISE} Hooks from built-in plugins run as usual.",
            )
        ),
        (ISOLATED_HELP.replace("--tools", ""), "--tools"),
        (ISOLATED_HELP.replace("--strict-mcp-config", ""), "--strict-mcp-config"),
        (ISOLATED_HELP.replace("--safe-mode", "--safe-mode-lite"), "--safe-mode"),
        ("", "lacks"),
    ],
)
async def test_a_version_that_cannot_promise_isolation_is_refused(
    cli: FakeCli, help_text: str, reason: str
) -> None:
    cli.write("echo should not happen", help_text)
    response = await cli.adapter().complete_turn(turn())
    assert reason in (response.error or "")
    health = await cli.adapter().health()
    assert (health.ok, reason in health.detail) == (False, True)
    assert not cli.was_run


@pytest.mark.parametrize(
    "promise",
    [
        PROMISE,
        "All managed hooks and managed plugins are also disabled.",
        "Managed hooks and\n                       plugins are disabled.",
    ],
)
async def test_a_plain_promise_by_the_mode_itself_is_accepted(cli: FakeCli, promise: str) -> None:
    cli.write(f"echo '{json.dumps(RESULT)}'", help_saying(promise))
    assert (await cli.adapter().complete_turn(turn())).text == "Buy it from a shop."


async def test_managed_settings_and_a_missing_login_are_refused(
    cli: FakeCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(cli_subscription, "MANAGED_SETTINGS", (tmp_path,))
        assert "managed settings" in ((await cli.adapter().complete_turn(turn())).error or "")
    monkeypatch.delenv(LOGIN_VARIABLE)
    assert LOGIN_VARIABLE in ((await cli.adapter().complete_turn(turn())).error or "")
    missing = cli.adapter(executable=str(tmp_path / "nowhere"))
    assert (await missing.complete_turn(turn())).stop_reason == "error"
    assert not cli.was_run


def test_only_a_standalone_local_server_may_use_it(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    workspace = open_workspace(tmp_path / "w.db")
    draft = ProfileDraft(name="CLI", adapter_type="cli_subscription")
    opted_in = {"allow_local_cli_adapter": True}
    for overrides, allowed in (
        ({}, False),
        (opted_in, True),
        ({**opted_in, "host": "0.0.0.0"}, False),
        ({**opted_in, "mode": "server"}, False),
        ({**opted_in, "mode": "server", "published_host": "127.0.0.1"}, False),
        ({**opted_in, "principals_file": tmp_path / "people.json"}, False),  # it is shared
    ):
        adapter = ProviderRegistry(workspace, make_settings(**overrides)).adapter(draft)
        assert isinstance(adapter, CLISubscriptionAdapter)
        assert adapter._is_allowed is allowed, overrides
    workspace.close()


# ------------------------------------------------------------------- through the Ask bar


@pytest.fixture
def owner(boot: Callable[..., Client], cli: FakeCli, monkeypatch: pytest.MonkeyPatch) -> Client:
    monkeypatch.setattr(CLISubscriptionAdapter, "_find", lambda _self: str(cli.path))
    client = boot(allow_local_cli_adapter=True)
    saved = client.post(
        "/llm/profiles", 201, name="Mine", adapter_type="cli_subscription", model=""
    )
    client.post(f"/llm/profiles/{saved['id']}/default")
    return client


def test_your_own_character_is_answered(owner: Client, cli: FakeCli) -> None:
    answer = owner.add_account("Iron A", "ironman").post("/ask", question="Where from?")
    assert (answer["mode"], answer["text"]) == ("ai", "Buy it from a shop.")
    assert cli.was_run


@pytest.mark.parametrize("mode", ["group_ironman", "clan_party"])
def test_a_character_in_a_group_is_refused_even_from_loopback(
    owner: Client, cli: FakeCli, mode: str
) -> None:
    group = owner.post("/groups", 201, name="Bois", mode=mode)["id"]
    member = owner.add_account("Member A", "group_ironman", group_id=group)
    answer = member.post("/ask", question="Where from?")
    assert answer["mode"] == "deterministic"
    assert "in a group" in answer["error"]
    assert not cli.was_run


# ------------------------------------------------------------------- running it boxed in


async def test_it_runs_isolated(
    cli: FakeCli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ANTHROPIC_API_KEY", "LLM_API_KEY", "CLAUDE_CONFIG_DIR", "NODE_OPTIONS"):
        monkeypatch.setenv(name, "must-not-leak")
    log = cli.log
    cli.write(
        f'cat > {log}/stdin; pwd > {log}/cwd; env > {log}/env; echo "$HOME" > {log}/home\n'
        f'ls -A "$HOME" . > {log}/files; for a in "$@"; do echo "$a"; done > {log}/args\n'
        f"echo '{json.dumps(RESULT)}'"
    )
    response = await cli.adapter().complete_turn(turn(model="opus"))
    assert response.text == "Buy it from a shop."
    assert response.usage.output_tokens == 6

    def logged(name: str) -> str:
        return (log / name).read_text().strip()

    assert "must-not-leak" not in logged("env")
    assert f"{LOGIN_VARIABLE}=test-login" in logged("env")
    for place in ("cwd", "home"):
        assert logged(place) not in (os.getcwd(), os.environ["HOME"])
        assert not os.path.exists(logged(place))  # noqa: ASYNC240
    assert ".claude" not in logged("files")

    arguments = (log / "args").read_text().split("\n")[:-1]
    assert arguments[arguments.index("--tools") + 1] == ""
    assert arguments[arguments.index("--setting-sources") + 1] == ""
    assert arguments[arguments.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= {*arguments}
    assert arguments[-2:] == ["--model", "opus"]
    # Prompts on the command line would be visible to other users in `ps`.
    assert "Hello" in logged("stdin")
    assert "Hello" not in logged("args")


def _is_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state != "Z"


async def _wait_until_dead(pid: int) -> None:
    for _ in range(100):
        if not _is_alive(pid):
            return
        await asyncio.sleep(0.02)
    pytest.fail(f"process {pid} is still running")


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_its_process_group_dies_with_the_turn(cli: FakeCli, how: str) -> None:
    child = cli.log / "child"
    cli.write(f"sleep 60 & echo $! > {child}.tmp; mv {child}.tmp {child}; wait")
    started = time.monotonic()
    deadline = 0.5 if how == "timeout" else 30
    task = asyncio.create_task(cli.adapter().complete_turn(turn(deadline_s=deadline)))
    while not child.exists():  # noqa: ASYNC110 - the other side is a shell script
        await asyncio.sleep(0.01)
    if how == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert "in time" in ((await task).error or "")
    assert time.monotonic() - started < 10
    await _wait_until_dead(int(child.read_text()))


async def test_its_output_and_exit_code_are_checked(
    cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli.write(f"echo '{json.dumps(RESULT)}'; exit 3")
    assert "code 3" in ((await cli.adapter().complete_turn(turn())).error or "")
    monkeypatch.setattr(cli_subscription, "MAX_STDOUT_BYTES", 10_000)
    cli.write("yes")
    assert "too much output" in ((await cli.adapter().complete_turn(turn())).error or "")


def test_only_its_documented_output_is_believed() -> None:
    assert parse_claude_json(json.dumps(RESULT)).text == "Buy it from a shop."
    failed = {**RESULT, "is_error": True, "result": "Not logged in"}
    assert "Not logged in" in (parse_claude_json(json.dumps(failed)).error or "")
    for other in ("", "plain text", "[]", "{}", json.dumps({**RESULT, "type": "event"})):
        assert parse_claude_json(other).stop_reason == "error", other
