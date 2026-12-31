"""Module entrypoint for `py -3.13 -m v2s` / `python -m v2s`."""

from __future__ import annotations

import sys

from v2s.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
