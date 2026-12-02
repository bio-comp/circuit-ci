#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
testdir=$(mktemp -d)
trap 'rm -rf "$testdir"' EXIT
python3 - "$testdir/fixture.bin" <<'PYTHON'
from binascii import crc_hqx
from pathlib import Path
import sys

# Synthetic layout with independent CPython CRC calculation. No module capture.
base = bytearray(256)
fields = {0: 0x23, 1: 0x11, 2: 0x0c, 3: 3, 4: 4, 12: 1, 13: 3, 18: 7, 125: 214, 128: 0x2b}
for offset, value in fields.items():
    base[offset] = value
for start in (0, 128):
    crc = crc_hqx(base[start:start + 126], 0)
    base[start + 126:start + 128] = crc.to_bytes(2, "little")
upper = bytearray(256)
upper[73:93] = b"TEST-SODIMM".ljust(20,b" ")
fixture = Path(sys.argv[1])
fixture.write_bytes(base + upper)
# Independent CRCs for every variant, including semantically invalid inputs.
variants = {
    "2rx8": {0: 0x24, 4: 0x85, 12: 9, 18: 5, 125: 0},
    "1rx16": {4: 0x45, 12: 2, 18: 6, 125: 83},
    "2rx16": {4: 0x44, 12: 10, 18: 10, 125: 0},
    "rank3": {12: 0x11},
    "x4": {12: 0},
    "ecc": {13: 0x0b},
    "density": {4: 0x0f},
    "timebase": {17: 1},
    "too_fast": {18: 5, 125: 255},
    "too_slow": {18: 10, 125: 1},
}
for name, overrides in variants.items():
    block = bytearray(base)
    for offset, value in overrides.items():
        block[offset] = value
    for start in (0, 128):
        block[start + 126:start + 128] = crc_hqx(
            block[start:start + 126], 0
        ).to_bytes(2, "little")
    fixture.with_suffix("." + name).write_bytes(block + upper)
PYTHON
"${CXX:-c++}" -std=c++17 -Wall -Wextra -Werror -pedantic check.cpp -o "$testdir/check"
"$testdir/check" "$testdir/fixture.bin"
"${CXX:-c++}" -std=c++17 -Wall -Wextra -Werror -pedantic check_bus.cpp -o "$testdir/check_bus"
"$testdir/check_bus" "$testdir/fixture.bin"
