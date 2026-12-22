import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rvwr.output import timestamp, write


class OutputTests(unittest.TestCase):
    def test_history_and_atomic_latest(self):
        with tempfile.TemporaryDirectory() as root:
            result = {"timestamp": timestamp(), "verdict": "approved"}
            write(root, result)
            write(root, result)
            directory = Path(root) / ".rvwr"
            self.assertEqual(json.loads((directory / "review.json").read_text()), result)
            self.assertEqual(len(list((directory / "history").glob("*.json"))), 2)
            with patch("rvwr.output.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    write(root, {**result, "verdict": "cancelled"})
            self.assertEqual(json.loads((directory / "review.json").read_text()), result)
            self.assertEqual(list(directory.glob("*.tmp")), [])
