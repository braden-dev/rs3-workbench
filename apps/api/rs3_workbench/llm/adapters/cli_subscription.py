"""One-shot use of the owner's own ``claude`` login. Off unless opted in, and fails closed.

The CLI is an agent with a shell, so it is only ever started when all of this holds:

- the workbench is standalone on the owner's machine, and the owner opted in;
- the question comes straight from this machine, about a character that is in no group. The
  answer would otherwise be built from, or for, somebody else on a personal subscription;
- the installed version *documents* that it can run with no tools, no MCP servers, no plugins and
  no hooks, an organisation's managed ones included. See ``_isolation_gap``.

It then runs in an empty home and working directory with a stripped environment and bounded
output, and its whole process group is killed when the turn ends for any reason.
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import tempfile
from pathlib import Path
from typing import Any, Literal

from rs3_workbench.llm.ports import LLMPort
from rs3_workbench.llm.schemas import (
    ModelInfo,
    ProviderHealth,
    TurnRequest,
    TurnResponse,
    Usage,
)

CliName = Literal["claude", "codex"]

MAX_STDOUT_BYTES = 2_000_000
MAX_STDERR_BYTES = 64_000
REAP_TIMEOUT_S = 5
PROBE_TIMEOUT_S = 20
# The only things passed on from the server's environment, besides the login below.
_KEPT_ENV = ("PATH", "LANG", "LC_ALL")
# With an empty home there is no saved login; `claude setup-token` prints one for this variable.
LOGIN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][\w.:/\[\]-]*$")

_CLAUDE_ARGS = (
    *("-p", "--output-format", "json", "--safe-mode", "--tools", "", "--strict-mcp-config"),
    *("--mcp-config", '{"mcpServers":{}}', "--setting-sources", "", "--disable-slash-commands"),
    *("--no-session-persistence", "--system-prompt", "Answer from the text you are given."),
)
_REQUIRED_FLAGS = [part for part in _CLAUDE_ARGS if part.startswith("--")]

# Where an administrator can install settings and hooks that no flag turns off.
MANAGED_SETTINGS = (
    Path("/etc/claude-code"),
    Path("/Library/Application Support/ClaudeCode"),
)
# The mode that has to make the promise, and its own entry in ``--help``: up to the next option,
# heading or blank line.
ISOLATION_MODE = "--safe-mode"
_MODE_ENTRY = re.compile(
    rf"^[ \t]+{ISOLATION_MODE}(?P<text>[ \t]+\S.*(?:\n(?![ \t]+-{{1,2}}\w)[ \t]+\S.*)*)$", re.M
)
# The promise, as a complete sentence. Deliberately narrow: "are not disabled", "can be disabled"
# and "are disabled unless ..." are a word away and mean something else.
_PROMISE = re.compile(
    r"(?:all )?managed hooks and (?:managed )?plugins are (?:also |always )?disabled", re.I
)
# Any other sentence about these is one this code doesn't understand, wherever it stands.
_ABOUT_MANAGED = re.compile(
    r"\b(?:managed|polic(?:y|ies)|admin\w*|organi[sz]ation\w*|enterprise)\b", re.I
)
# Next to the promise, words like these could be taking part of it back.
_QUALIFIES = re.compile(
    r"\b(?:not|cannot|\w+n['’]t|never|no longer|still|unless|except\w*|only|but|however|although|"
    r"though|unaffected|remains?|(?:hooks?|plugins?)\b.*\b(?:run|runs|load|loads|apply|applies|"
    r"enabled|active))\b",
    re.I,
)
_USE_AN_API_PROFILE = "Use a local model or an API key profile instead."


class _OutputTooLargeError(Exception):
    pass


class CLISubscriptionAdapter(LLMPort):
    provider_id = "cli_subscription"
    supports_tools = False

    def __init__(self, *, cli: CliName, is_allowed: bool, executable: str | None = None) -> None:
        """``is_allowed`` must already combine the opt-in setting with single-user local mode."""
        self._cli = cli
        self._is_allowed = is_allowed
        self._executable = executable

    async def complete_turn(self, request: TurnRequest) -> TurnResponse:
        if not self._is_allowed:
            return TurnResponse.failure(_DISABLED)
        if not request.is_local_request:
            return TurnResponse.failure("The CLI provider only answers requests from this computer")
        if request.is_shared_context:
            return TurnResponse.failure(
                "The CLI provider is for your own characters only, not one that is in a group"
            )
        if request.model and not _MODEL_NAME.match(request.model):
            return TurnResponse.failure("That is not a valid model name")
        if refusal := await self._refusal():
            return TurnResponse.failure(refusal)
        try:
            code, stdout, stderr = await _run(
                self._argv(request.model),
                _render_prompt(request),
                request.deadline_s,
                login=os.environ[LOGIN_VARIABLE],
            )
        except TimeoutError:
            return TurnResponse.failure(f"{self._cli} did not finish in time and was stopped")
        except _OutputTooLargeError:
            return TurnResponse.failure(f"{self._cli} produced too much output and was stopped")
        except OSError as exc:
            return TurnResponse.failure(f"Could not start {self._cli}: {exc.strerror}")
        response = parse_claude_json(stdout)
        if code != 0 and response.stop_reason != "error":
            return TurnResponse.failure(f"{self._cli} exited with code {code}")
        if response.stop_reason == "error" and code != 0 and (hint := stderr.strip()[-300:]):
            response.error = f"{response.error} ({hint})"
        return response

    async def list_models(self) -> list[ModelInfo]:
        return []  # the CLI can't list them; an empty model name means its default

    async def health(self) -> ProviderHealth:
        if refusal := await self._refusal():
            return ProviderHealth(ok=False, detail=refusal)
        return ProviderHealth(ok=True, detail=f"Using {self._find()}")

    def _find(self) -> str | None:
        return self._executable or shutil.which(self._cli)

    async def _refusal(self) -> str | None:
        """Why this CLI can't be used here, if it can't."""
        if not self._is_allowed:
            return _DISABLED
        if os.name != "posix":
            return "The CLI provider needs Linux or macOS, where stray processes can be reaped"
        if self._cli != "claude":
            return (
                f"`{self._cli}` has no documented way to use its login without its own settings "
                f"and hooks, so it is not run. {_USE_AN_API_PROFILE}"
            )
        executable = self._find()
        if executable is None:
            return f"`{self._cli}` was not found on PATH"
        if gap := await _isolation_gap(executable):
            return f"`{self._cli}` is not run, because {gap}. {_USE_AN_API_PROFILE}"
        if not os.environ.get(LOGIN_VARIABLE):
            return f"{LOGIN_VARIABLE} is not set on the server; `claude setup-token` prints one"
        return None

    def _argv(self, model: str) -> list[str]:
        return [
            self._find() or self._cli,
            *_CLAUDE_ARGS,
            *(("--model", model) if model else ()),
        ]


_DISABLED = (
    "The CLI provider is disabled. It needs RS3WB_ALLOW_LOCAL_CLI_ADAPTER=true "
    "and a local, loopback-only server"
)


async def _isolation_gap(executable: str) -> str | None:
    """What stops this CLI from being provably free of tools, hooks and MCP servers.

    Judged from what the installed version says about itself, asked in the same empty home it
    would run in. Only one plain promise, made by the very mode it is started in, will do. Silence
    isn't a promise, and nor is any wording that isn't recognised.
    """
    if any(path.exists() for path in MANAGED_SETTINGS):
        return "this computer has managed settings for it, whose hooks can't be turned off"
    try:
        code, output, _ = await _run([executable, "--help"], "", PROBE_TIMEOUT_S)
    except (TimeoutError, OSError, _OutputTooLargeError):
        return "its options could not be checked"
    text = " ".join(output.split())
    missing = [
        flag for flag in _REQUIRED_FLAGS if not re.search(rf"(?<![\w-]){flag}(?![\w-])", text)
    ]
    if code != 0 or missing:
        return f"this version lacks {', '.join(missing) or 'a readable --help'}"
    if not _promises_isolation(output):
        return (
            f"this version's {ISOLATION_MODE} does not guarantee that hooks and plugins are off: "
            "those managed by an organisation may still run"
        )
    return None


def _promises_isolation(help_text: str) -> bool:
    entries = list(_MODE_ENTRY.finditer(help_text))
    if len(entries) != 1:
        return False
    entry = entries[0]
    own = _sentences(entry["text"])
    beside = [sentence for sentence in own if not _PROMISE.fullmatch(sentence)]
    elsewhere = help_text[: entry.start()] + "\n\n" + help_text[entry.end() :]
    return (
        len(beside) < len(own)
        and not any(_QUALIFIES.search(sentence) for sentence in beside)
        and not any(_ABOUT_MANAGED.search(s) for s in (*beside, *_sentences(elsewhere)))
    )


def _sentences(text: str) -> list[str]:
    parts = re.split(r"[.;](?=\s|$)|\n[ \t]*(?=\n|-)", text)
    return [sentence for part in parts if (sentence := " ".join(part.split()))]


async def _run(
    argv: list[str], prompt: str, deadline_s: float, *, login: str = ""
) -> tuple[int, str, str]:
    env = {name: os.environ[name] for name in _KEPT_ENV if name in os.environ}
    if login:
        env[LOGIN_VARIABLE] = login
    with (
        tempfile.TemporaryDirectory(prefix="rs3wb-cli-") as cwd,
        tempfile.TemporaryDirectory(prefix="rs3wb-home-", ignore_cleanup_errors=True) as home,
    ):
        # No saved settings, hooks, plugins, MCP servers or instructions to be found.
        env |= {
            "HOME": home,
            "XDG_CONFIG_HOME": f"{home}/.config",
            "XDG_CACHE_HOME": f"{home}/.cache",
            "XDG_DATA_HOME": f"{home}/.local/share",
            "XDG_STATE_HOME": f"{home}/.local/state",
            "CLAUDE_CONFIG_DIR": f"{home}/.claude",
        }
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,  # its own process group, so children die with it
        )
        stdin, out, err = process.stdin, process.stdout, process.stderr
        assert stdin is not None
        assert out is not None
        assert err is not None
        try:
            async with asyncio.timeout(deadline_s), asyncio.TaskGroup() as tasks:
                tasks.create_task(_feed(stdin, prompt.encode()))
                stdout = tasks.create_task(_read_capped(out, MAX_STDOUT_BYTES))
                stderr = tasks.create_task(_read_capped(err, MAX_STDERR_BYTES))
                code = tasks.create_task(process.wait())
        except* _OutputTooLargeError as group:
            raise _OutputTooLargeError from group
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            # asyncio only reports the exit once both pipes reach their end, which they never
            # do while a full one sits unread.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(REAP_TIMEOUT_S):
                    await asyncio.gather(_discard(out), _discard(err), process.wait())
    return code.result(), stdout.result(), stderr.result()


async def _feed(stream: asyncio.StreamWriter, data: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stream.write(data)
        await stream.drain()
        stream.close()


async def _read_capped(stream: asyncio.StreamReader, limit: int) -> str:
    data = bytearray()
    while chunk := await stream.read(65536):
        data += chunk
        if len(data) > limit:
            raise _OutputTooLargeError
    return data.decode(errors="replace")


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(65536):
        pass


def _render_prompt(request: TurnRequest) -> str:
    return "\n\n".join(
        f"<{message.role}>\n{message.text}\n</{message.role}>"
        for message in request.messages
        if message.text
    )


def parse_claude_json(stdout: str) -> TurnResponse:
    """``claude -p --output-format json`` prints a single result object."""
    try:
        payload = json.loads(stdout)
        if payload["type"] != "result":
            raise ValueError("not a result")
        text = payload.get("result") or ""
        if payload.get("is_error") or payload.get("subtype") != "success":
            return TurnResponse.failure(f"claude reported: {text[:300] or payload.get('subtype')}")
        return TurnResponse(text=text.strip(), usage=_usage(payload.get("usage")))
    except (ValueError, KeyError, TypeError, AttributeError):
        return TurnResponse.failure("claude printed something other than its documented output")


def _usage(raw: Any) -> Usage:
    raw = raw if isinstance(raw, dict) else {}
    return Usage(
        input_tokens=raw.get("input_tokens") or 0, output_tokens=raw.get("output_tokens") or 0
    )
