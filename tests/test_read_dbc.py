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

import concurrent.futures
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import datasus

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(REPO_ROOT, "tests", "data")
SCRIPT_PATH = os.path.join(REPO_ROOT, "scripts", "dbc2dbf.py")

SIDS_EXPECTED_SHA256 = (
    "22f28a22e2df2806d148faca86a075b5fa54be37ab8355d02eb43805e1f06e8e"
)
STORM_EXPECTED_SHA256 = (
    "2ff44eb89e798a3e22a835770d595449e1359058a8e9191710f25a8f2fdd1d9d"
)


class TestReadDbcAndCExtensionFixes(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir.name

    def tearDown(self):
        self._tmpdir.cleanup()

    def _run_with_isolated_tempdir(self, fn):
        iso_tmp = os.path.join(self.tmpdir, "iso_tmp")
        os.makedirs(iso_tmp, exist_ok=True)
        prev_tempdir = tempfile.tempdir
        tempfile.tempdir = iso_tmp
        try:
            result = fn()
        finally:
            tempfile.tempdir = prev_tempdir
        leftovers = os.listdir(iso_tmp)
        self.assertEqual(leftovers, [], f"Leaked temporary files: {leftovers}")
        return result

    def test_read_dbc_returns_all_100_records_and_unlinks_temp_file(self):
        try:
            import dbfread  # noqa: F401
        except ImportError:
            self.skipTest("dbfread not installed in this Python environment")

        for fname in ("sids.dbc", "storm.dbc"):
            with self.subTest(fixture=fname):
                src = os.path.join(DATA_DIR, fname)
                dbf = self._run_with_isolated_tempdir(lambda s=src: datasus.read_dbc(s))
                records = list(dbf)
                self.assertEqual(len(records), 100)
                self.assertFalse(os.path.exists(dbf.filename))

    def test_read_dbc_missing_dbfread_raises_module_not_found_and_cleans_up(self):
        src = os.path.join(DATA_DIR, "storm.dbc")

        def _call():
            with mock.patch.dict(sys.modules, {"dbfread": None}):
                with self.assertRaises(ModuleNotFoundError):
                    datasus.read_dbc(src)

        self._run_with_isolated_tempdir(_call)

    def test_leftover_bytes_raise_datasus_error_cleanly_on_decompress_and_read_dbc(self):
        src = os.path.join(DATA_DIR, "storm.dbc")
        with open(src, "rb") as fh:
            orig = fh.read()

        for label, suffix in (("1_byte", b"\xff"), ("5000_bytes", b"\xff" * 5000)):
            with self.subTest(trailing=label):
                bad_path = os.path.join(self.tmpdir, f"trailing_{label}.dbc")
                out_path = os.path.join(self.tmpdir, f"trailing_{label}.dbf")
                with open(bad_path, "wb") as fh:
                    fh.write(orig + suffix)

                with self.assertRaisesRegex(datasus.error, "leftover bytes"):
                    datasus.decompress(bad_path, out_path)

                def _call_read(p=bad_path):
                    with self.assertRaisesRegex(datasus.error, "leftover bytes"):
                        datasus.read_dbc(p)

                self._run_with_isolated_tempdir(_call_read)

    def test_concurrent_multithreaded_decompression_is_thread_safe(self):
        fixtures = [
            (os.path.join(DATA_DIR, "sids.dbc"), SIDS_EXPECTED_SHA256),
            (os.path.join(DATA_DIR, "storm.dbc"), STORM_EXPECTED_SHA256),
        ]

        def _worker(idx):
            src, expected_sha = fixtures[idx % 2]
            dst = os.path.join(self.tmpdir, f"thread_{idx}.dbf")
            rc = datasus.decompress(src, dst)
            with open(dst, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            return rc, digest, expected_sha

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(40)))

        for rc, digest, expected_sha in results:
            self.assertEqual(rc, 0)
            self.assertEqual(digest, expected_sha)

    def test_cli_script_shebang_success_and_error_handling(self):
        with open(SCRIPT_PATH, "r", encoding="utf-8") as fh:
            first_line = fh.readline().strip()
        self.assertEqual(first_line, "#!/usr/bin/env python3")

        out_path = os.path.join(self.tmpdir, "cli_storm.dbf")
        ok = subprocess.run(
            [sys.executable, SCRIPT_PATH, os.path.join(DATA_DIR, "storm.dbc"), out_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        with open(out_path, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), STORM_EXPECTED_SHA256)

        missing_args = subprocess.run(
            [sys.executable, SCRIPT_PATH],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing_args.returncode, 1)
        self.assertIn("usage:", missing_args.stderr)

        bad_input = subprocess.run(
            [sys.executable, SCRIPT_PATH, os.path.join(self.tmpdir, "nope.dbc"), out_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_input.returncode, 1)
        self.assertIn("dbc2dbf.py:", bad_input.stderr)
        self.assertNotIn("Traceback", bad_input.stderr)


if __name__ == "__main__":
    unittest.main()
