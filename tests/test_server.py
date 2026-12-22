from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import tempfile
import unittest

from rvwr.output import write
from rvwr.server import handler_for, ReviewError, ReviewSession


FILES = [{"old_path": "a.py", "new_path": "a.py", "status": "modified", "binary": False,
          "hunks": [{"header": "@@ -0,0 +1 @@", "old_start": 0, "new_start": 1,
                     "lines": [{"type": "add", "new_line": 1, "content": "hello"}]}]}]


def request(session, method="GET", path="/api/diff", body=None, authorized=True, raw=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    fields = {"Host": "127.0.0.1", "Content-Length": str(len(data)), **(headers or {})}
    if authorized:
        fields["Authorization"] = "Bearer " + session.token
    wire = f"{method} {path} HTTP/1.0\r\n" + "".join(f"{key}: {value}\r\n" for key, value in fields.items()) + "\r\n"
    # Exercise the actual HTTP request parser and handler without opening a port.
    class Connection:
        def __init__(self):
            self.output = io.BytesIO()
        def makefile(self, mode, *_args):
            return io.BytesIO(wire.encode() + data) if mode == "rb" else self.output
        def sendall(self, data):
            self.output.write(data)
        def settimeout(self, _timeout):
            pass
    connection = Connection()
    handler_for(session)(connection, ("127.0.0.1", 1234), object())
    head, response = connection.output.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), response


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.session = ReviewSession(FILES, lambda result: None)

    def test_routes_and_auth(self):
        self.assertEqual(request(self.session, path="/", authorized=False)[0], 200)
        self.assertIn(b"rvwr", request(self.session, path="/")[1])
        self.assertEqual(request(self.session, path="/review.js", authorized=False)[0], 200)
        self.assertEqual(request(self.session, path="/review.css", authorized=False)[0], 200)
        self.assertEqual(request(self.session, authorized=False)[0], 401)
        code, body = request(self.session)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["stats"]["additions"], 1)
        self.assertEqual(request(self.session, "POST", "/api/finalize", {"verdict": "cancelled"}, authorized=False)[0], 401)
        self.assertEqual(request(self.session, path="/missing")[0], 404)

    def test_draft_persists_only_for_review_and_patch(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as state, patch.dict("os.environ", XDG_STATE_HOME=state):
            def start(files=FILES, review_id="1" * 32):
                return ReviewSession(files, lambda result: None, review_id=review_id)
            session = start()
            draft = dict(revision="2" * 32, file=0, mode="split", summary_comment="unfinished",
                         read_lines=["0:0:0"], line_comments=[{"file": "a.py", "comment": "feedback"}],
                         editor={"text": "typing", "location": {"file": "a.py"}})
            body = dict(key=session.draft_key, draft=draft, base=None)
            def save(body, **kwargs):
                return request(session, "POST", "/api/draft", body, **kwargs)[0]
            self.assertEqual(save(body, authorized=False), 401)
            self.assertEqual(save(body), 200)
            self.assertEqual(save(body), 200)
            self.assertFalse(session.done.is_set())
            self.assertEqual(json.loads(request(start())[1])["draft"], draft)
            self.assertIsNone(start(review_id="9" * 32).draft["revision"])
            self.assertIsNone(start([{**FILES[0], "binary": True}]).draft["revision"])
            newer = dict(draft, revision="3" * 32)
            self.assertEqual(save(dict(body, draft=newer)), 409)
            self.assertEqual(save(dict(body, draft=newer, base=draft["revision"])), 200)
            self.assertEqual(request(session, "POST", "/api/finalize",
                                     dict(verdict="cancelled", draft_revision=draft["revision"]))[0], 409)
            self.assertEqual(save(dict(body, draft=dict(newer, read_lines=["bogus"]))), 400)
            session.cancel()
            self.assertEqual(save(body), 409)
            session.discard_draft()
            self.assertFalse(session.draft_path.exists())

    def test_invalid_payloads(self):
        invalid = [None, [], {"verdict": []}, {"verdict": "bad"}, {"verdict": "approved"},
                   {"verdict": "cancelled", "extra": True},
                   {"verdict": "cancelled", "read_lines": [{}]},
                   {"verdict": "cancelled", "read_lines": ["unknown"]},
                   {"verdict": "cancelled", "summary_comment": []},
                   {"verdict": "cancelled", "line_comments": [None]},
                   {"verdict": "cancelled", "line_comments": [{"file": "a.py", "line": 99, "side": "new", "comment": "bad"}]},
                   {"verdict": "cancelled", "line_comments": [{"file": "a.py", "line": True, "side": "new", "comment": "bad"}]}]
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(request(self.session, "POST", "/api/finalize", raw=json.dumps(body).encode())[0], 400)
        self.assertEqual(request(self.session, "POST", "/api/finalize", raw=b'{} {}')[0], 400)
        self.assertEqual(request(self.session, "POST", "/api/finalize", raw=b'\xff')[0], 400)
        self.assertEqual(request(self.session, "POST", "/api/finalize", headers={"Content-Length": str(3 << 20)})[0], 413)
        self.assertFalse(self.session.done.is_set())

    def test_verdicts_persist_before_completion(self):
        for verdict in ("approved", "changes_requested", "cancelled"):
            with self.subTest(verdict=verdict), tempfile.TemporaryDirectory() as root:
                session = ReviewSession(FILES, lambda result: write(root, result))
                body = {"verdict": verdict, "read_lines": ["0:0:0", "0:0:0"], "summary_comment": "feedback",
                        "line_comments": [{"file": "a.py", "line": 1, "side": "new", "comment": "fix this"}, {"file": "a.py", "comment": "file feedback"}]}
                if verdict == "approved":
                    body.update(summary_comment="", line_comments=[])
                self.assertEqual(request(session, "POST", "/api/finalize", body)[0], 200)
                self.assertTrue(session.done.is_set())
                saved = json.loads((Path(root) / ".rvwr/review.json").read_text())
                self.assertEqual(saved["verdict"], verdict)
                self.assertEqual(saved["read_coverage"], 1)
                self.assertEqual(saved["line_comments"], body["line_comments"])
                self.assertEqual(request(session, "POST", "/api/finalize", body)[0], 409)

    def test_save_failure_allows_retry(self):
        def fail(_result):
            raise OSError("disk full")
        self.session.save = fail
        self.assertEqual(request(self.session, "POST", "/api/finalize", {"verdict": "cancelled"})[0], 500)
        self.assertIsNone(self.session.result)
        self.assertFalse(self.session.done.is_set())
        self.session.save = lambda result: None
        self.assertEqual(request(self.session, "POST", "/api/finalize", {"verdict": "cancelled"})[0], 200)

    def test_selection_comments(self):
        files = [{**FILES[0], "hunks": [{"lines": [
            {"type": "del", "old_line": 1, "content": "😀before"},
            {"type": "add", "new_line": 1, "content": "after"},
            {"type": "ctx", "old_line": 2, "new_line": 2, "content": "context"},
        ]}]}]
        session = ReviewSession(files, lambda result: None)
        start = {"file": "a.py", "line": 1, "side": "old", "comment": "Review this range"}
        span = {"start_column": 1, "end_line": 1, "end_side": "new", "end_column": 3, "view": "unified"}
        for overrides in (
            {"view": "split"}, {"start_column": 8}, {"end_column": True}, {"end_line": 99},
            {"end_side": "old", "end_column": 0},
        ):
            with self.subTest(overrides=overrides):
                comment = {**start, "range": {**span, **overrides}}
                body = {"verdict": "changes_requested", "line_comments": [comment]}
                self.assertEqual(request(session, "POST", "/api/finalize", body)[0], 400)
        comments = [
            {**start, "range": span},
            {**start, "range": {**span, "end_side": "old", "end_column": 7, "view": "split"}},
            {**start, "range": {**span, "end_side": "old", "end_line": 2, "view": "split"}},
        ]
        body = {"verdict": "changes_requested", "line_comments": comments}
        self.assertEqual(request(session, "POST", "/api/finalize", body)[0], 200)
        self.assertEqual(session.result["line_comments"], comments)

    def test_concurrent_finalize_and_interrupt(self):
        def submit(_):
            try:
                self.session.finalize({"verdict": "changes_requested", "line_comments": [
                    {"file": "a.py", "line": 1, "side": "new", "comment": "fix this"},
                ]})
                return 200
            except ReviewError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=8) as workers:
            codes = list(workers.map(submit, range(8)))
        self.assertEqual(codes.count(200), 1)
        self.assertEqual(codes.count(409), 7)
        self.assertEqual(self.session.cancel()["verdict"], "changes_requested")

    def test_metadata_approval(self):
        session = ReviewSession([{**FILES[0], "hunks": []}], lambda result: None)
        self.assertEqual(request(session, "POST", "/api/finalize", {"verdict": "approved"})[0], 400)
        self.assertEqual(request(session, "POST", "/api/finalize", {"verdict": "approved", "read_lines": ["0:meta"]})[0], 200)

    def test_verdict_requires_cursor_coverage_and_correct_comment_state(self):
        hunk = FILES[0]["hunks"][0]
        context = {"type": "ctx", "old_line": 1, "new_line": 2, "content": "context"}
        session = ReviewSession([{**FILES[0], "hunks": [{**hunk, "lines": [*hunk["lines"], context]}]}],
                                lambda result: None)
        coverage = ["0:0:0", "0:0:1"]
        approval = {"verdict": "approved", "read_lines": coverage}
        comment = {"file": "a.py", "line": 1, "side": "new", "comment": "fix this"}
        for body in (
            {**approval, "read_lines": coverage[:1]},
            {**approval, "line_comments": [comment]},
            {**approval, "summary_comment": "feedback"},
            {"verdict": "changes_requested", "read_lines": coverage},
        ):
            self.assertEqual(request(session, "POST", "/api/finalize", body)[0], 400)
        self.assertEqual(request(session, "POST", "/api/finalize", approval)[0], 200)

    def test_request_changes_with_overall_feedback_only(self):
        body = {"verdict": "changes_requested", "summary_comment": "  "}
        self.assertEqual(request(self.session, "POST", "/api/finalize", body)[0], 400)
        body["summary_comment"] = "Break this change into smaller steps."
        self.assertEqual(request(self.session, "POST", "/api/finalize", body)[0], 200)
        self.assertEqual(self.session.result["summary_comment"], body["summary_comment"])
        self.assertEqual(self.session.result["line_comments"], [])
