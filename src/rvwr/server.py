"""Authenticated localhost review API, using Python's standard HTTP server."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files as resources
import json
import secrets
import threading
from urllib.parse import urlsplit

from . import registry
from .diff import statistics
from .output import timestamp

MAX_BODY = 2 << 20


class ReviewError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class ReviewSession:
    def __init__(self, files, save, context=None, review_id=None):
        self.context = context or {}
        self.files = files
        self.save = save
        self.token = secrets.token_hex(32)
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.result = None
        self.required = set()
        for fi, file in enumerate(files):
            if not file["hunks"]:
                self.required.add(f"{fi}:meta")
            for hi, hunk in enumerate(file["hunks"]):
                self.required.update(f"{fi}:{hi}:{li}" for li in range(len(hunk["lines"])))

        digest = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.draft_key = (review_id or self.token[:32]) + "-" + digest
        self.draft_path = (registry.directory().parent / "drafts" / (self.draft_key + ".json")
                           if review_id else None)
        self.draft = {"revision": None}
        if self.draft_path and self.draft_path.exists():
            self.draft = json.loads(self.draft_path.read_text())

    def save_draft(self, body):
        if not isinstance(body, dict) or body.get("key") != self.draft_key:
            raise ReviewError(400, "Invalid draft snapshot")
        draft = body.get("draft")
        if (not isinstance(draft, dict) or not isinstance(draft.get("revision"), str)
                or not registry.valid_id(draft["revision"])
                or not {"line_comments", "read_lines", "summary_comment"} <= draft.keys()):
            raise ReviewError(400, "Invalid draft revision")
        self.validate_feedback(draft)
        if draft.get("mode") not in ("split", "unified"):
            raise ReviewError(400, "Invalid draft layout")
        file = draft.get("file")
        if type(file) is not int or not 0 <= file < len(self.files):
            raise ReviewError(400, "Invalid draft file")
        cursor = draft.get("cursor")
        if cursor is not None and not (
            isinstance(cursor, dict) and isinstance(cursor.get("id"), str) and cursor["id"] in self.required
            and cursor.get("side") in ("old", "new") and type(cursor.get("column")) is int and cursor["column"] >= 0
        ):
            raise ReviewError(400, "Invalid draft cursor")
        editor = draft.get("editor")
        if editor is not None and not (
            isinstance(editor, dict) and isinstance(editor.get("text"), str)
            and isinstance(editor.get("location"), dict)
            and self.valid_comment({**editor["location"], "comment": "draft"})
        ):
            raise ReviewError(400, "Invalid comment draft")
        with self.lock:
            if self.result is not None:
                raise ReviewError(409, "Review already submitted")
            if draft == self.draft:
                return
            current = self.draft["revision"]
            if body.get("base") != current and not (current and body.get("in_flight") == current):
                raise ReviewError(409, "This review changed in another tab. Reload to use its saved draft.")
            if self.draft_path:
                registry.atomic_json(self.draft_path, draft)
            self.draft = draft

    def discard_draft(self):
        if self.draft_path:
            self.draft_path.unlink(missing_ok=True)
        self.draft = {"revision": None}

    def valid_comment(self, comment):
        if not isinstance(comment, dict) or set(comment) - {"file", "line", "side", "comment", "range"}:
            return False
        if not isinstance(comment.get("comment"), str) or not comment["comment"].strip():
            return False
        line, side = comment.get("line", 0), comment.get("side", "")
        if type(line) is not int or not isinstance(side, str):
            return False
        for file in self.files:
            if comment.get("file") != (file["new_path"] or file["old_path"]):
                continue
            if line == 0 and side == "":
                return "range" not in comment
            if line <= 0 or side not in {"old", "new"}:
                return False
            entries = [entry for hunk in file["hunks"] for entry in hunk["lines"]]
            start = next((i for i, entry in enumerate(entries) if entry.get(side + "_line") == line), None)
            if start is None:
                return False
            if "range" not in comment:
                return True
            span = comment["range"]
            if not isinstance(span, dict) or set(span) != {"start_column", "end_line", "end_side", "end_column", "view"}:
                return False
            first, last = span["start_column"], span["end_column"]
            end_line, end_side = span["end_line"], span["end_side"]
            if any(type(value) is not int for value in (first, last, end_line)):
                return False
            if end_side not in ("old", "new") or span["view"] not in ("split", "unified"):
                return False
            if span["view"] == "split" and end_side != side:
                return False
            end = next((i for i, entry in enumerate(entries) if entry.get(end_side + "_line") == end_line), None)
            if end is None or (end, last) <= (start, first):
                return False
            return 0 <= first <= len(entries[start]["content"]) and 0 <= last <= len(entries[end]["content"])
        return False

    def validate_feedback(self, body):
        read = body.get("read_lines", [])
        comments = body.get("line_comments", [])
        summary = body.get("summary_comment", "")
        if not isinstance(read, list) or not all(isinstance(item, str) for item in read):
            raise ReviewError(400, "Invalid read lines")
        seen = set(read)
        if not seen <= self.required:
            raise ReviewError(400, "Unknown read line")
        coverage = len(seen) / len(self.required) if self.required else 1.0
        if not isinstance(summary, str) or not isinstance(comments, list) or not all(self.valid_comment(c) for c in comments):
            raise ReviewError(400, "Invalid comment or location")
        return comments, summary, coverage

    def finalize(self, body):
        if not isinstance(body, dict) or set(body) - {"verdict", "summary_comment", "line_comments", "read_lines", "draft_revision"}:
            raise ReviewError(400, "Invalid review fields")
        verdict = body.get("verdict")
        if verdict not in ("approved", "changes_requested", "cancelled"):
            raise ReviewError(400, "Invalid verdict")
        comments, summary, coverage = self.validate_feedback(body)
        if verdict == "approved":
            if comments or summary.strip():
                raise ReviewError(400, "Remove all comments before approving")
            if coverage != 1:
                raise ReviewError(400, "Visit every diff line with the cursor before approving")
        if verdict == "changes_requested" and not (comments or summary.strip()):
            raise ReviewError(400, "Add a comment or overall feedback before requesting changes")
        result = {"timestamp": timestamp(), "verdict": verdict, "summary_comment": summary,
                  "line_comments": comments, "diff_stats": statistics(self.files), "read_coverage": coverage}
        with self.lock:
            if self.result is not None:
                raise ReviewError(409, "Review already submitted")
            if "draft_revision" in body and body["draft_revision"] != self.draft["revision"]:
                raise ReviewError(409, "This review changed in another tab. Reload before submitting.")
            try:
                self.save(result)
            except OSError as error:
                raise ReviewError(500, f"Could not save review: {error}") from error
            self.result = result
        return result

    def cancel(self):
        """Serialize interrupts with a possibly in-flight submission."""
        with self.lock:
            if self.result is None:
                result = {"timestamp": timestamp(), "verdict": "cancelled", "summary_comment": "Review interrupted.",
                          "line_comments": [], "diff_stats": statistics(self.files), "read_coverage": 0.0}
                self.save(result)
                self.result = result
            self.done.set()
            return self.result


def handler_for(session):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_args):
            pass  # stdout is reserved for the final review JSON.

        def respond(self, status, body, content_type="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def authorized(self):
            actual = self.headers.get("Authorization", "").encode("utf-8")
            return secrets.compare_digest(actual, ("Bearer " + session.token).encode())

        def do_GET(self):
            path = urlsplit(self.path).path
            assets = {
                "/icon.svg": ("icon.svg", "image/svg+xml"),
                "/": ("index.html", "text/html"),
                "/review.css": ("review.css", "text/css"),
                "/review.js": ("review.js", "text/javascript"),
            }
            if path in assets:
                name, mime = assets[path]
                self.respond(200, resources("rvwr").joinpath("web", name).read_bytes(), mime + "; charset=utf-8")
            elif path == "/api/status":
                identity = hashlib.sha256(session.token.encode("ascii")).hexdigest()
                self.respond(200 if session.result is None else 410, identity.encode("ascii"), "text/plain")
            elif not self.authorized():
                self.respond(401, {"error": "Unauthorized"})
            elif path == "/api/diff":
                self.respond(200, {"files": session.files, "stats": statistics(session.files), "context": session.context,
                                   "draft_key": session.draft_key, "draft": session.draft})
            else:
                self.respond(404, {"error": "Not found"})

        def do_POST(self):
            if not self.authorized():
                self.respond(401, {"error": "Unauthorized"})
                return
            path = urlsplit(self.path).path
            if path not in ("/api/finalize", "/api/draft"):
                self.respond(404, {"error": "Not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if self.headers.get("Transfer-Encoding") or length < 0:
                    raise ReviewError(400, "Content-Length required; transfer encoding unsupported")
                if length > MAX_BODY:
                    raise ReviewError(413, "Review body too large")
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ReviewError(400, "Incomplete request body")
                body = json.loads(raw)
                if path == "/api/draft":
                    session.save_draft(body)
                else:
                    session.finalize(body)
            except (ValueError, UnicodeError):
                self.respond(400, {"error": "Invalid review JSON"})
            except OSError as error:
                self.respond(500, {"error": f"Could not save draft: {error}"})
            except ReviewError as error:
                self.respond(error.status, {"error": str(error)})
            else:
                try:
                    self.respond(200, {"ok": True})
                finally:
                    # Commit is durable even if the browser disconnects during the response.
                    if path == "/api/finalize":
                        session.done.set()
    return Handler


def create_server(session, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(session))
    server.daemon_threads = True
    return server
