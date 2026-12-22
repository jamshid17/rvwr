import errno
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        env = patch.dict(os.environ, XDG_STATE_HOME=state.name)
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)

    def command(self, *args):
        return [sys.executable, str(ROOT / "rvwr"), "--no-browser", "--repo", str(self.root), *args]

    def test_demo_url_is_reusable_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as empty:
            command = [sys.executable, str(ROOT / "rvwr"), "demo", "--no-browser", "--port", "0"]
            with subprocess.Popen(command, cwd=empty, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                    url = proc.stdout.readline().strip()
                    self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/demo/$")
                    for asset in ("", "demo-data.js", "review.css", "review.js", "icon.svg", ""):
                        with urlopen(url + asset, timeout=3) as response:
                            self.assertEqual(response.status, 200)
                            self.assertTrue(response.read())
                finally:
                    proc.terminate()
            self.assertEqual(list(Path(empty).iterdir()), [])
            self.assertEqual(list(Path(os.environ["XDG_STATE_HOME"]).iterdir()), [])

    def test_no_changes(self):
        result = subprocess.run(self.command(), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        review = json.loads(result.stdout)
        self.assertEqual(review["verdict"], "approved")
        self.assertEqual(review["diff_stats"]["files_changed"], 0)
        self.assertTrue((self.root / ".rvwr/review.json").exists())

    def test_errors_and_help(self):
        for args in [("--port", "-1"), ("--port", "65536"), ("--diff-mode", "bad"), ("--repo", str(self.root / "missing"))]:
            result = subprocess.run(self.command(*args), capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertEqual(result.stdout, "")
        self.assertEqual(subprocess.run(self.command("--help"), capture_output=True).returncode, 0)

    def test_discover_and_reopen_concurrent_reviews(self):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", 0))
            except PermissionError:
                self.skipTest("Environment prohibits localhost listeners")
        live = []
        launcher = [sys.executable, str(ROOT / "rvwr")]
        for agent in ("Codex", "OpenCode"):
            repo = self.root / agent
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / "edit").write_text("new file\n")
            proc = subprocess.Popen(launcher + ["--no-browser", "--repo", str(repo), "--agent", agent,
                                               "--session-id", agent, "--turn-id", "turn-1"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            self.addCleanup(proc.stderr.close)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            self.assertTrue(select.select([proc.stderr], [], [], 5)[0])
            url = proc.stderr.readline().strip().removeprefix("Review changes: ")
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            live.append((agent, proc, url))

        def command(*args):
            return subprocess.run(launcher + list(args), capture_output=True, text=True, timeout=5,
                                  env=dict(os.environ, BROWSER="/usr/bin/true %s"))

        self.assertEqual(command("status").stdout.count("pending "), 2)
        for agent, proc, url in live:
            status = command("status", "--session", agent)
            self.assertEqual(status.returncode, 0)
            review_id = status.stdout.split()[1]
            opened = command("open", review_id)
            self.assertEqual(opened.returncode, 0, opened.stderr)
            self.assertEqual(opened.stdout.strip(), url)
            proc.kill()
            proc.wait()
            self.assertIn("unavailable", command("status", "--session", agent).stdout)
            self.assertEqual(command("open", review_id).returncode, 3)

    def test_patch_sources(self):
        (self.root / "unrelated").write_text("dirty")
        patch = self.root / "turn.patch"
        patch.write_bytes(b"")
        for source in (str(patch), "-"):
            result = subprocess.run(self.command("--patch-file", source), input=b"", capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["diff_stats"]["files_changed"], 0)

        for data in (b"not a diff", b"diff --git a/x b/x\n", b"diff --git a/x b/x\n@@ -1 +1 @@\n-old\n"):
            result = subprocess.run(self.command("--patch-file", "-"), input=data, capture_output=True)
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertFalse(result.stdout)
        for args in [("--patch-file", "missing-file"), ("--patch-file", "-", "--diff-mode", "working")]:
            result = subprocess.run(self.command(*args), capture_output=True)
            self.assertEqual(result.returncode, 3)

    def test_turn_patch_review(self):
        patch = b"""diff --git a/file name b/file name
--- a/file name
+++ b/file name
@@ -80 +80 @@
-old
+agent edit
diff --git a/new b/new
new file mode 100644
--- /dev/null
+++ b/new
@@ -0,0 +1 @@
+created
diff --git a/gone b/gone
deleted file mode 100644
--- a/gone
+++ /dev/null
@@ -1 +0,0 @@
-removed
"""
        (self.root / "file name").write_text("unrelated earlier edit")
        (self.root / "other").write_text("dirty")
        source = self.root / "changes.patch"
        source.write_bytes(patch)
        for arg in (str(source), "-"):
            with socket.socket() as probe:
                try:
                    probe.bind(("127.0.0.1", 0))
                except PermissionError:
                    self.skipTest("Environment prohibits localhost listeners")
            with subprocess.Popen(self.command("--patch-file", arg, "--agent=OpenCode",
                                               "--session-title=Review <A&B>", "--session-id=test-session"), stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                try:
                    if arg == "-":
                        proc.stdin.write(patch)
                        proc.stdin.close()
                    self.assertTrue(select.select([proc.stderr], [], [], 10)[0])
                    url, token = proc.stderr.readline().decode().strip().removeprefix("Review changes: ").split("#")
                    headers = {"Authorization": "Bearer " + token}
                    with urlopen(Request(url + "api/diff", headers=headers), timeout=5) as response:
                        payload = json.load(response)
                    self.assertEqual(payload["context"], {"agent": "OpenCode", "session_title": "Review <A&B>",
                                                         "session_id": "test-session", "repository": str(self.root.resolve())})
                    files = payload["files"]
                    self.assertEqual([f["status"] for f in files], ["modified", "added", "deleted"])
                    self.assertEqual(files[0]["hunks"][0]["lines"][1],
                                     {"new_line": 80, "type": "add", "content": "agent edit"})
                    comment = {"file": "file name", "side": "new", "line": 80, "comment": "Revise"}
                    body = json.dumps({"verdict": "changes_requested", "line_comments": [comment]}).encode()
                    with urlopen(Request(url + "api/finalize", data=body, headers=headers), timeout=5):
                        pass
                    self.assertEqual(proc.wait(timeout=10), 1)
                    self.assertEqual(json.load(proc.stdout)["line_comments"], [comment])
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_full_flow(self):
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
        except OSError as error:
            if error.errno in (errno.EPERM, errno.EACCES):
                self.skipTest("Environment prohibits localhost listeners; run outside sandbox")
            raise
        (self.root / "new.py").write_text("hello\n")
        for verdict, code in (("approved", 0), ("changes_requested", 1), ("cancelled", 2)):
            with self.subTest(verdict=verdict):
                process = subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    ready, _, _ = select.select([process.stderr], [], [], 10)
                    self.assertTrue(ready, "CLI did not print URL")
                    line = process.stderr.readline().strip()
                    self.assertTrue(line.startswith("Review changes: "), line)
                    url, token = line.removeprefix("Review changes: ").split("#", 1)
                    comments = [{"file": "new.py", "line": 1, "side": "new", "comment": "Review this"}] if code == 1 else []
                    data = json.dumps({"verdict": verdict, "read_lines": ["0:0:0"], "line_comments": comments}).encode()
                    req = Request(url + "api/finalize", data=data, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                    with urlopen(req, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                    stdout, stderr = process.communicate(timeout=10)
                    self.assertEqual(process.returncode, code, stderr)
                    self.assertEqual(json.loads(stdout)["verdict"], verdict)
                    self.assertEqual(json.loads((self.root / ".rvwr/review.json").read_text())["verdict"], verdict)
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()
