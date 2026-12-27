# Copyright 2026 Daniela Petruzalek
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

import hashlib
import os
import struct
import sys
import tempfile
import types
import unittest

import datasus

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

# Baseline outputs captured from main @ 5f5e3db before HEA-0004 changes.
SIDS_EXPECTED_BYTES = 17282
SIDS_EXPECTED_SHA256 = (
    "22f28a22e2df2806d148faca86a075b5fa54be37ab8355d02eb43805e1f06e8e"
)
STORM_EXPECTED_BYTES = 7325
STORM_EXPECTED_SHA256 = (
    "2ff44eb89e798a3e22a835770d595449e1359058a8e9191710f25a8f2fdd1d9d"
)


def _build_pkware_huffman_codes(rep_table):
    """Build (inverted_code_bits, bit_length) table matching blast.c construct()."""
    lengths = []
    for byte in rep_table:
        count = (byte >> 4) + 1
        bit_len = byte & 0x0F
        lengths.extend([bit_len] * count)

    max_bits = max(lengths)
    codes = {}
    first = 0
    for bit_len in range(1, max_bits + 1):
        for sym, sym_len in enumerate(lengths):
            if sym_len == bit_len:
                inv = first ^ ((1 << bit_len) - 1)
                codes[sym] = (inv, bit_len)
                first += 1
        first <<= 1
    return codes


# Exact tables from datasus/blast.c (lenlen and distlen).
_LEN_CODES = _build_pkware_huffman_codes([2, 35, 36, 53, 38, 23])
_DIST_CODES = _build_pkware_huffman_codes([2, 20, 53, 230, 247, 151, 248])


class _BitWriter:
    def __init__(self):
        self._buf = bytearray()
        self._acc = 0
        self._bits = 0

    def write_lsb(self, value, nbits):
        self._acc |= (value & ((1 << nbits) - 1)) << self._bits
        self._bits += nbits
        while self._bits >= 8:
            self._buf.append(self._acc & 0xFF)
            self._acc >>= 8
            self._bits -= 8

    def write_huffman(self, code_msb, nbits):
        for shift in range(nbits - 1, -1, -1):
            self.write_lsb((code_msb >> shift) & 1, 1)

    def finish(self):
        if self._bits:
            self._buf.append(self._acc & 0xFF)
            self._acc = 0
            self._bits = 0
        return bytes(self._buf)


def build_crafted_dbc(
    repeat_chunks,
    header_size=32,
    num_records=10,
    record_len=100,
    fill_byte=0x41,
):
    """Create a valid .dbc file whose PKWare DCL stream expands to header_size + 1 + 518*repeat_chunks bytes."""
    header = bytearray(header_size)
    header[0] = 0x03  # dBase III version marker
    struct.pack_into("<I", header, 4, num_records)
    struct.pack_into("<H", header, 8, header_size)
    struct.pack_into("<H", header, 10, record_len)
    crc_placeholder = b"\x00\x00\x00\x00"

    # PKWare DCL header: lit=0 (uncoded literals), dict=4 (1024-byte window).
    bw = _BitWriter()
    bw.write_lsb(0, 8)
    bw.write_lsb(4, 8)

    # First literal byte (flag=0 + 8-bit literal).
    bw.write_lsb(0, 1)
    bw.write_lsb(fill_byte, 8)

    # Repeat (length=518, distance=1): symbol 15 -> base 264 + extra 254 = 518.
    len15_code, len15_bits = _LEN_CODES[15]
    dist0_code, dist0_bits = _DIST_CODES[0]
    for _ in range(repeat_chunks):
        bw.write_lsb(1, 1)
        bw.write_huffman(len15_code, len15_bits)
        bw.write_lsb(254, 8)
        bw.write_huffman(dist0_code, dist0_bits)
        bw.write_lsb(0, 4)

    # End-of-stream marker: length=519 -> symbol 15 + extra 255.
    bw.write_lsb(1, 1)
    bw.write_huffman(len15_code, len15_bits)
    bw.write_lsb(255, 8)

    return bytes(header) + crc_placeholder + bw.finish()


class TestDecompressSecurity(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir.name

    def tearDown(self):
        self._tmpdir.cleanup()

    def _tmp(self, name):
        return os.path.join(self.tmpdir, name)

    def test_format_grounded_constants_exposed(self):
        self.assertEqual(datasus.DEFAULT_MAX_OUTPUT_BYTES, 2 * 1024 * 1024 * 1024)
        self.assertEqual(datasus.MAX_EXPANSION_RATIO, 100)

    def test_valid_fixtures_match_baseline_exactly(self):
        cases = [
            ("sids.dbc", SIDS_EXPECTED_BYTES, SIDS_EXPECTED_SHA256),
            ("storm.dbc", STORM_EXPECTED_BYTES, STORM_EXPECTED_SHA256),
        ]
        for fname, expected_bytes, expected_sha256 in cases:
            for mode, kwargs in (
                ("default", {}),
                ("explicit_none", {"max_output_bytes": None}),
                ("explicit_disable", {"max_output_bytes": 0}),
            ):
                with self.subTest(fixture=fname, mode=mode):
                    src = os.path.join(DATA_DIR, fname)
                    dst = self._tmp(f"{fname}_{mode}.dbf")
                    rc = datasus.decompress(src, dst, **kwargs)
                    self.assertEqual(rc, 0)
                    with open(dst, "rb") as fh:
                        out = fh.read()
                    self.assertEqual(len(out), expected_bytes)
                    self.assertEqual(hashlib.sha256(out).hexdigest(), expected_sha256)

    def test_explicit_positive_cap_boundary(self):
        src = os.path.join(DATA_DIR, "storm.dbc")
        dst_ok = self._tmp("storm_exact.dbf")
        self.assertEqual(
            datasus.decompress(src, dst_ok, max_output_bytes=STORM_EXPECTED_BYTES), 0
        )
        self.assertEqual(os.path.getsize(dst_ok), STORM_EXPECTED_BYTES)

        dst_fail = self._tmp("storm_over.dbf")
        with self.assertRaisesRegex(datasus.error, "max_output_bytes limit"):
            datasus.decompress(src, dst_fail, STORM_EXPECTED_BYTES - 1)
        self.assertLessEqual(os.path.getsize(dst_fail), STORM_EXPECTED_BYTES - 1)

    def test_dbf_header_self_consistency_bound_blocks_mismatch(self):
        # Compressed ~600 B (100x ratio = ~60 KB), but header declares 10 * 100 = 1,000 B (+ 4096 slack = 5,128 B).
        # Stream expands to ~103 KB -> DBF header bound must trigger first.
        src = self._tmp("dbf_mismatch.dbc")
        dst = self._tmp("dbf_mismatch.dbf")
        bomb_dbc = build_crafted_dbc(
            repeat_chunks=200, header_size=32, num_records=10, record_len=100
        )
        with open(src, "wb") as fh:
            fh.write(bomb_dbc)

        with self.assertRaisesRegex(datasus.error, "DBF header declared size"):
            datasus.decompress(src, dst)
        self.assertLessEqual(os.path.getsize(dst), 32 + 10 * 100 + 4096)

        # Explicit disable (0) allows full expansion without artificial block.
        dst_unlim = self._tmp("dbf_mismatch_unlim.dbf")
        self.assertEqual(datasus.decompress(src, dst_unlim, max_output_bytes=0), 0)
        self.assertEqual(os.path.getsize(dst_unlim), 32 + 1 + 200 * 518)

    def test_100x_expansion_ratio_guard_blocks_lying_header_bomb(self):
        # ~5.5 KB compressed -> 100x ratio cap ~550 KB.
        # Header lies with 100,000 * 100 = 10 MB so DBF bound does not trip first,
        # while stream attempts >1.03 MB (~190x ratio) -> 100x ratio guard must trigger.
        src = self._tmp("ratio_bomb.dbc")
        dst = self._tmp("ratio_bomb.dbf")
        bomb_dbc = build_crafted_dbc(
            repeat_chunks=2000, header_size=32, num_records=100_000, record_len=100
        )
        self.assertLess(len(bomb_dbc), 6000)
        with open(src, "wb") as fh:
            fh.write(bomb_dbc)

        with self.assertRaisesRegex(datasus.error, "100x expansion ratio limit"):
            datasus.decompress(src, dst)
        self.assertLessEqual(os.path.getsize(dst), len(bomb_dbc) * 100)

        # Explicit disable (0) permits legitimate non-standard oversized expansion.
        dst_unlim = self._tmp("ratio_bomb_unlim.dbf")
        self.assertEqual(datasus.decompress(src, dst_unlim, 0), 0)
        self.assertEqual(os.path.getsize(dst_unlim), 32 + 1 + 2000 * 518)

    def test_truncated_inputs_lt_10_bytes_fail_cleanly(self):
        for payload in (b"", b"\x03", b"\x03" * 8, b"\x03" * 9):
            with self.subTest(length=len(payload)):
                src = self._tmp(f"trunc_{len(payload)}.dbc")
                dst = self._tmp(f"trunc_{len(payload)}.dbf")
                with open(src, "wb") as fh:
                    fh.write(payload)
                with self.assertRaisesRegex(datasus.error, "truncated dbc file"):
                    datasus.decompress(src, dst)
                self.assertEqual(os.path.getsize(dst), 0)

    def test_zero_and_too_small_header_sizes_fail_cleanly(self):
        for declared_size, pattern in ((0, "header size is 0"), (16, "32-byte DBF header")):
            with self.subTest(declared_size=declared_size):
                src = self._tmp(f"hdr_{declared_size}.dbc")
                dst = self._tmp(f"hdr_{declared_size}.dbf")
                payload = bytearray(32)
                payload[0] = 0x03
                struct.pack_into("<H", payload, 8, declared_size)
                with open(src, "wb") as fh:
                    fh.write(payload)
                with self.assertRaisesRegex(datasus.error, pattern):
                    datasus.decompress(src, dst)
                self.assertEqual(os.path.getsize(dst), 0)

    def test_short_header_fails_without_writing_uninitialized_heap(self):
        src = self._tmp("short_header.dbc")
        dst = self._tmp("short_header.dbf")
        payload = bytearray(20)
        payload[0] = 0x03
        struct.pack_into("<H", payload, 8, 512)
        with open(src, "wb") as fh:
            fh.write(payload)
        with self.assertRaisesRegex(datasus.error, "header shorter than declared size"):
            datasus.decompress(src, dst)
        self.assertEqual(os.path.getsize(dst), 0)

    def test_header_exceeding_explicit_cap_fails_before_writing(self):
        src = self._tmp("header_over_cap.dbc")
        dst = self._tmp("header_over_cap.dbf")
        with open(src, "wb") as fh:
            fh.write(build_crafted_dbc(repeat_chunks=1, header_size=64, num_records=10, record_len=60))
        with self.assertRaisesRegex(datasus.error, "max_output_bytes limit"):
            datasus.decompress(src, dst, 32)
        self.assertEqual(os.path.getsize(dst), 0)

    def test_crafted_pkware_stream_roundtrips_under_format_bounds(self):
        src = self._tmp("small_valid.dbc")
        dst = self._tmp("small_valid.dbf")
        # 1 + 2 * 518 = 1037 bytes of data, declared honestly as 10 * 104 = 1040 B.
        dbc = build_crafted_dbc(
            repeat_chunks=2, header_size=32, num_records=10, record_len=104, fill_byte=0x41
        )
        with open(src, "wb") as fh:
            fh.write(dbc)
        self.assertEqual(datasus.decompress(src, dst), 0)
        with open(dst, "rb") as fh:
            out = fh.read()
        self.assertEqual(len(out), 32 + 1 + 2 * 518)
        self.assertEqual(out[32:], b"A" * (1 + 2 * 518))

    def test_invalid_max_output_bytes_on_decompress_and_read_dbc(self):
        src = os.path.join(DATA_DIR, "storm.dbc")
        dst = self._tmp("invalid_arg.dbf")

        for bad_val in (-1, -(1 << 80), 1 << 64):
            with self.subTest(fn="decompress", value=bad_val):
                with self.assertRaises(ValueError):
                    datasus.decompress(src, dst, bad_val)
            with self.subTest(fn="read_dbc", value=bad_val):
                with self.assertRaises(ValueError):
                    datasus.read_dbc(src, bad_val)
            with self.subTest(fn="read_dbc_kw", value=bad_val):
                with self.assertRaises(ValueError):
                    datasus.read_dbc(src, max_output_bytes=bad_val)

        for bad_type in (True, False, "1024", 1.5):
            with self.subTest(fn="decompress", value=bad_type):
                with self.assertRaises(TypeError):
                    datasus.decompress(src, dst, bad_type)
            with self.subTest(fn="read_dbc", value=bad_type):
                with self.assertRaises(TypeError):
                    datasus.read_dbc(src, bad_type)

    def test_read_dbc_enforces_bounds_and_supports_override(self):
        bomb_path = self._tmp("read_dbc_bomb.dbc")
        bomb_dbc = build_crafted_dbc(
            repeat_chunks=200, header_size=32, num_records=10, record_len=100
        )
        with open(bomb_path, "wb") as fh:
            fh.write(bomb_dbc)

        # Default format-grounded guard blocks bomb in read_dbc().
        with self.assertRaisesRegex(datasus.error, "DBF header declared size"):
            datasus.read_dbc(bomb_path)

        # Explicit positive cap blocks storm.dbc in read_dbc().
        storm_path = os.path.join(DATA_DIR, "storm.dbc")
        with self.assertRaisesRegex(datasus.error, "max_output_bytes limit"):
            datasus.read_dbc(storm_path, max_output_bytes=100)

        # Explicit disable (0) allows read_dbc() to finish decompression and invoke dbfread.DBF.
        opened_paths = []
        observed_load = []
        observed_sizes = []
        fake_dbfread = types.ModuleType("dbfread")

        def _fake_dbf(path, load=False):
            opened_paths.append(path)
            observed_load.append(load)
            observed_sizes.append(os.path.getsize(path))
            return {"temp_path": path}

        fake_dbfread.DBF = _fake_dbf
        prev_mod = sys.modules.get("dbfread")
        sys.modules["dbfread"] = fake_dbfread
        try:
            res = datasus.read_dbc(bomb_path, max_output_bytes=0)
            self.assertEqual(len(opened_paths), 1)
            self.assertEqual(observed_load, [True])
            self.assertEqual(observed_sizes, [32 + 1 + 200 * 518])
            self.assertEqual(res["temp_path"], opened_paths[0])
            self.assertFalse(os.path.exists(opened_paths[0]))
        finally:
            if prev_mod is None:
                sys.modules.pop("dbfread", None)
            else:
                sys.modules["dbfread"] = prev_mod
            for p in opened_paths:
                if os.path.exists(p):
                    os.unlink(p)

    def test_corrupt_compressed_stream_and_missing_input_fail_cleanly(self):
        src = self._tmp("corrupt_stream.dbc")
        dst = self._tmp("corrupt_stream.dbf")
        header = bytearray(32)
        header[0] = 0x03
        struct.pack_into("<I", header, 4, 10)
        struct.pack_into("<H", header, 8, 32)
        struct.pack_into("<H", header, 10, 100)
        # Invalid PKWare lit flag (0x63 > 1) forces blast() error -1.
        with open(src, "wb") as fh:
            fh.write(bytes(header) + b"\x00\x00\x00\x00\x63\x04")
        with self.assertRaisesRegex(datasus.error, "error decompressing file"):
            datasus.decompress(src, dst)

        missing = self._tmp("does_not_exist.dbc")
        with self.assertRaises(datasus.error):
            datasus.decompress(missing, dst)
        with self.assertRaises(datasus.error):
            datasus.read_dbc(missing)


if __name__ == "__main__":
    unittest.main()
