"""One process per database file, enforced by the operating system.

The write lock in ``Database`` serialises the threads of one process. This stops a second
process (another server, extra uvicorn workers) from opening the same file and writing beside
it. The lock belongs to the open file, so it goes away even if the process is killed.
"""

import os
import sys
from pathlib import Path
from typing import IO


class DatabaseInUseError(RuntimeError):
    pass


class InstanceLock:
    def __init__(self, database: Path) -> None:
        self._database = database
        self._file: IO[bytes] | None = None

    def acquire(self) -> None:
        file = self._database.with_name(self._database.name + ".lock").open("ab")
        try:
            _lock(file.fileno())
        except OSError as exc:
            file.close()
            raise DatabaseInUseError(
                f"{self._database} is already open in another RS3 Workbench process. "
                "Run one process per data directory, with a single worker."
            ) from exc
        self._file = file

    def release(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


if sys.platform == "win32":
    import msvcrt

    def _lock(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
