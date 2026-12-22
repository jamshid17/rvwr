"""Private per-user review records shared with the agent hooks."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4
import webbrowser

from .output import timestamp


def directory():
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "rvwr" / "reviews"


def valid_id(value):
    return re.fullmatch(r"[a-f0-9]{32}", value) is not None


def new_record(args):
    review_id = os.environ.get("RVWR_REVIEW_ID") or uuid4().hex
    if not valid_id(review_id):
        raise ValueError("Invalid RVWR_REVIEW_ID")
    return dict(id=review_id, started=os.environ.get("RVWR_REVIEW_STARTED") or timestamp(),
                agent=args.agent or "Manual review", session=args.session_id, title=args.session_title,
                turn=args.turn_id, repo=str(Path(args.repository or args.repo).resolve()))


def update(record, state, **details):
    atomic_json(directory() / (record["id"] + ".json"), dict(record, state=state, **details))


def atomic_json(path, value):
    folder = path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
        try:
            json.dump(value, out)
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def live_url(record):
    if record["state"] != "pending":
        return None
    url = record.get("url", "")
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})/#([a-f0-9]{64})", url)
    if not match or not 0 < int(match[1]) <= 65535:
        return None
    conn = http.client.HTTPConnection("127.0.0.1", int(match[1]), timeout=0.6)
    try:
        # A stopped server's port can be reused. Prove its identity before
        # handing the capability URL to a browser.
        conn.request("GET", "/api/status")
        response = conn.getresponse()
        expected = hashlib.sha256(match[2].encode("ascii")).hexdigest()
        if response.status == 200 and response.read(65) == expected.encode("ascii"):
            return url
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return None


def status(session=None):
    records = []
    for path in directory().glob("*.json"):
        record = json.loads(path.read_text())
        if not session or record.get("session") == session:
            records.append(record)
    seen = set()
    for r in sorted(records, key=lambda row: row["started"], reverse=True):
        key = (r["agent"], r["repo"], r.get("session"))
        state = r["state"]
        if state == "pending" and not live_url(r):
            state = "unavailable"
        if key in seen and state != "pending":
            continue
        seen.add(key)
        print(f'{state:<18} {r["id"]}  {r["agent"]}  {r["repo"]}')
        print("  " + " · ".join(str(value) for value in (r["started"], r.get("title"),
              r.get("session"), r.get("turn"), r.get("reason")) if value))
    if not records:
        print("No hook event or review recorded" + (f" for session {session}." if session else "."))


def reopen(review_id):
    if not valid_id(review_id):
        raise ValueError("Expected a review ID from rvwr status")
    path = directory() / (review_id + ".json")
    if not path.exists():
        raise ValueError("Unknown review ID")
    record = json.loads(path.read_text())
    url = live_url(record)
    if not url:
        state = record["state"]
        raise ValueError("Review server is unavailable" if state == "pending" else f"Review is {state}")
    print(url, flush=True)
    if not webbrowser.open(url):
        print("Open the URL above in your browser.", file=sys.stderr)
