"""The current code must still reproduce the frozen SYNTHETIC results."""
import json
import tempfile
import unittest
from pathlib import Path

import baseline


class BaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((baseline.FROZEN / "manifest.json").read_text("utf-8"))
        cls.folder = tempfile.TemporaryDirectory()
        cls.output = Path(cls.folder.name)
        baseline.reproduce(cls.output)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def test_frozen_files_were_not_edited(self):
        for name, expected in self.manifest["outputs"].items():
            self.assertEqual(baseline.file_hash(baseline.FROZEN / name), expected, name)

    def test_same_input_is_generated(self):
        self.assertEqual(baseline.input_hash(self.output / "recon.db"),
                         self.manifest["input_hash"])

    def test_outputs_reproduce_exactly(self):
        for name, expected in self.manifest["outputs"].items():
            self.assertEqual(baseline.file_hash(self.output / name), expected, name)

    def test_refuses_to_overwrite(self):
        with self.assertRaises(SystemExit):
            baseline.freeze()


if __name__ == "__main__":
    unittest.main()
