"""Module entrypoint for `python -m skill_base` / `py -3.13 -m skill_base`."""

from __future__ import annotations

import sys

from skill_base.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
