#!/usr/bin/env python3
"""Convert a DATASUS .dbc file into a .dbf file."""

import sys

import datasus


def usage() -> None:
    print("dbc2dbf.py: convert datasus *.dbc file to *.dbf", file=sys.stderr)
    print("usage:", file=sys.stderr)
    print("dbc2dbf.py file.dbc file.dbf", file=sys.stderr)


def main() -> int:
    """Decompress a *.dbc file into a *.dbf file."""
    if len(sys.argv) < 3:
        usage()
        return 1

    try:
        return datasus.decompress(sys.argv[1], sys.argv[2])
    except (datasus.error, ValueError) as exc:
        print(f"dbc2dbf.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
