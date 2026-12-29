"""Check that a frozen sidecar works by itself, the way the desktop app runs it.

python scripts/smoke_sidecar.py ../desktop/src-tauri/binaries/rs3-workbench-api-<triple>
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

START_TIMEOUT_S = 60
STOP_TIMEOUT_S = 15


def main() -> None:
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="rs3wb-smoke-") as scratch:
        data_dir = Path(scratch) / "data"
        # Twice on the same data: the second start shows that the first let go of its locks.
        for attempt in ("first start", "restart"):
            check(binary, data_dir, attempt)
    print("OK")


def check(binary: Path, data_dir: Path, attempt: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("RS3WB_")}
    env |= {"RS3WB_SIDECAR_MODE": "1", "RS3WB_PORT": "0", "RS3WB_DATA_DIR": str(data_dir)}
    started = time.monotonic()
    process = subprocess.Popen(
        [str(binary)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
        cwd=data_dir.parent,
    )
    assert process.stdin
    assert process.stdout
    try:
        line = process.stdout.readline()
        print(f"{attempt}: {line.decode().strip()} after {time.monotonic() - started:.1f}s")
        ready = json.loads(line)
        assert ready["rs3wb_ready"] is True
        base = f"http://127.0.0.1:{ready['port']}/api"

        health = request(f"{base}/health")
        assert health["status"] == "ok", health
        status = request(f"{base}/sync/status")
        assert status["teleports"] >= 65, status  # docs/teleports.yaml was bundled
        seeded = request(f"{base}/sync/seed-fixtures", method="POST")
        assert seeded["guides"] >= 1, seeded  # so were the golden fixtures
        print(f"  health {health}")
        print(f"  {status['teleports']} teleports, seeded {seeded}")

        stopping = time.monotonic()
        process.stdin.close()
        assert process.stdout.read() == b"", "more than the one line on stdout"
        code = process.wait(STOP_TIMEOUT_S)
        assert code == 0, f"exit code {code}"
        # Closing the last connection folds the write-ahead log back in and removes it.
        assert not list(data_dir.glob("*.db-wal")), "the databases were not closed cleanly"
        # Read once it has let go of the file. docs/region_gates.yaml was bundled.
        conn = sqlite3.connect(data_dir / "knowledge.db")
        (gates,) = conn.execute("SELECT count(*) FROM region_gates").fetchone()
        conn.close()
        assert gates >= 20, f"{gates} region gates"
        print(f"  stdin closed: exit 0 after {time.monotonic() - stopping:.1f}s, no WAL left")
    finally:
        if process.poll() is None:
            process.kill()


def request(url: str, method: str = "GET") -> dict[str, Any]:
    call = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(call, timeout=START_TIMEOUT_S) as response:
        return json.load(response)


if __name__ == "__main__":
    main()
