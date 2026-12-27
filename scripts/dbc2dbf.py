#!/usr/bin/env python3
# Copyright 2023 Daniela Petruzalek
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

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
