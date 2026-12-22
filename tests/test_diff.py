import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from rvwr.diff import decode_path, load, parse, statistics


class ParserTests(unittest.TestCase):
    def test_patch_and_metadata(self):
        raw = b'''diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -2,2 +2,2 @@ function
-old
+new
 context
\\ No newline at end of file
diff --git "a/\\303\\251.txt" "b/\\303\\251.txt"
new file mode 100644
--- /dev/null
+++ "b/\\303\\251.txt"
@@ -0,0 +1 @@
+hello
diff --git a/old b/new
similarity index 100%
rename from old
rename to new
diff --git a/image.png b/image.png
Binary files a/image.png and b/image.png differ
'''
        files = parse(raw)
        self.assertEqual(len(files), 4)
        self.assertEqual(files[0]["hunks"][0]["lines"][0]["old_line"], 2)
        self.assertEqual(files[0]["hunks"][0]["lines"][1]["new_line"], 2)
        self.assertEqual(files[1]["new_path"], "é.txt")
        self.assertEqual(files[1]["old_path"], "")
        self.assertEqual(files[1]["status"], "added")
        self.assertEqual(files[2]["status"], "renamed")
        self.assertTrue(files[3]["binary"])
        self.assertEqual(statistics(files), {"files_changed": 4, "additions": 2, "deletions": 1})

    def test_paths_and_long_lines(self):
        for path in ['a/file with spaces.txt\t', '"a/file\\tname"', '"a/\\303\\251.txt"', '"a/quote\\"name"']:
            self.assertTrue(decode_path(path))
        self.assertEqual(decode_path('"a/\\303\\251.txt"'), "é.txt")
        content = "x" * 100000 + "\u2028still same line\r"
        files = parse(("diff --git a/a b/a\n@@ -0,0 +1 @@\n+" + content + "\n").encode())
        self.assertEqual(files[0]["hunks"][0]["lines"][0]["content"], content)
        with self.assertRaises(ValueError):
            parse(b"diff --git a/a b/a\n@@ broken\n")


class GitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), "-c", "core.hooksPath=" + os.devnull, *args], input=b"", check=True, capture_output=True).stdout

    def test_modes_and_untracked_files(self):
        name = "file with spaces.txt"
        file = self.root / name
        file.write_text("first\n")
        self.git("add", ".")
        root, files = load(self.root)
        self.assertEqual(root.resolve(), self.root.resolve())
        self.assertEqual(files[0]["new_path"], name)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "initial")
        file.write_text("second\n")
        self.git("add", ".")
        file.write_text("third\n")
        (self.root / "new-é.txt").write_text("untracked\n")
        (self.root / "empty").touch()
        (self.root / ".rvwr").mkdir()
        (self.root / ".rvwr" / "review.json").write_text("ignored")
        for mode in ("head", "staged", "working"):
            with self.subTest(mode=mode):
                _, files = load(self.root, mode)
                self.assertEqual(len(files), 1 if mode == "staged" else 3)
                lines = files[0]["hunks"][0]["lines"]
                self.assertEqual(lines[1]["content"], "second" if mode == "staged" else "third")
                if mode != "staged":
                    self.assertEqual({f["new_path"] for f in files[1:]}, {"empty", "new-é.txt"})
        with self.assertRaises(ValueError):
            load(self.root, "bad")

    def test_empty_repository(self):
        self.assertEqual(load(self.root)[1], [])
