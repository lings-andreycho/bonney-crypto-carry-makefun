#!/usr/bin/env python3
"""Entrypoint for Bonney Crypto Carry.

Two jobs, kept apart on purpose:

* In the make.fun sandbox (this file living at /bot/main.py) the only
  scored act is copying the bind receipt PREDICTED.json to /output, byte
  for byte.  No network, no trading, no surprises.
* Anywhere else, running this file simply hands over to the live bot in
  python/main.py, which is dry-run unless DRY_RUN=0 is set explicitly.
"""

from __future__ import annotations

import runpy
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sandbox_copy() -> bool:
    """True when we are the sandbox entrypoint and the copy is done."""
    if HERE != Path("/bot"):
        return False
    source = HERE / "PREDICTED.json"
    target_dir = Path("/output")
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target_dir / "PREDICTED.json")
    return True


def main() -> int:
    if sandbox_copy():
        return 0
    bot = HERE / "python" / "main.py"
    sys.argv = [str(bot), *sys.argv[1:]]
    runpy.run_path(str(bot), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
