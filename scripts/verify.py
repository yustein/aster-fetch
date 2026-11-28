"""Run local release checks on the operator's own machine, without hosted CI.

Tests are offline. An isolated package build may retrieve build dependencies from
the configured package registry when they are not already cached.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    for arguments in (
        ["-m", "ruff", "check", "."],
        ["-m", "pytest", "-q"],
        ["-m", "build"],
    ):
        print(f"Running {' '.join(arguments)}", flush=True)
        completed = subprocess.run([sys.executable, *arguments], cwd=root, check=False)
        if completed.returncode:
            return completed.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
