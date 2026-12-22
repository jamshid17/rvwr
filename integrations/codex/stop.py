#!/usr/bin/env python3
"""Review the current Codex turn's diff when that turn is ready to stop."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import NAMESPACE_URL, uuid4, uuid5


def log_path():
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "rvwr" / "codex.log"


def open_log():
    path = log_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8", buffering=1)


def record_event(record, state, reason=None):
    folder = log_path().parent / "reviews"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
        try:
            json.dump(dict(record, state=state, reason=reason), out)
            out.close()
            os.replace(out.name, folder / (record["id"] + ".json"))
        finally:
            Path(out.name).unlink(missing_ok=True)


def next_review_id(payload):
    """Edit hooks and Stop independently select the same unused ID for this turn."""
    session, turn = payload.get("session_id"), payload.get("turn_id")
    if not session or not turn:
        return uuid4().hex
    folder = log_path().parent / "reviews"
    attempt = 0
    while True:
        key = json.dumps(["rvwr", "Codex", session, turn, attempt])
        review_id = uuid5(NAMESPACE_URL, key).hex
        if not (folder / (review_id + ".json")).exists():
            return review_id
        attempt += 1  # A correction or retry can reuse a Codex turn ID.


def response_hint(payload):
    if not payload.get("session_id") or not payload.get("turn_id"):
        return {}
    review_id = next_review_id(payload)
    return {"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "additionalContext": (
            "If this turn leaves file changes for review, include this line once in your final response: "
            f"rvwr review: `rvwr open {review_id}`. The command opens the review once the Stop hook launches it."
        ),
    }}


def git_path(path):
    # Quote paths as Git does, including tabs and non-ASCII bytes.
    return '"' + ''.join(chr(b) if 32 <= b < 127 and chr(b) not in ('"', chr(92))
                         else chr(92) + format(b, '03o') for b in os.fsencode(path)) + '"'


def file_patch(path, change, root, cwd):
    def relative(name):
        return Path(os.path.normpath(cwd / name)).relative_to(root).as_posix()

    old = relative(path)
    new = relative(change["move_path"]) if change.get("move_path") else old
    a, b = git_path("a/" + old), git_path("b/" + new)
    header = f"diff --git {a} {b}\n"
    kind = change["type"]
    if kind == "update":
        if new != old:
            header += f"rename from {git_path(old)}\nrename to {git_path(new)}\n"
        hunk = change["unified_diff"]
        return header + (f"--- {a}\n+++ {b}\n" + hunk if hunk else "")
    if kind not in ("add", "delete"):
        raise ValueError(f"unknown Codex change type {kind}")
    added = kind == "add"
    header += "new file mode 100644\n" if added else "deleted file mode 100644\n"
    content = change["content"]
    if not content:
        return header
    lines = content.removesuffix("\n").split("\n")
    extent = f"1,{len(lines)}"
    hunk = f"--- /dev/null\n+++ {b}\n@@ -0,0 +{extent} @@\n" if added else (
        f"--- {a}\n+++ /dev/null\n@@ -{extent} +0,0 @@\n")
    hunk += "".join(("+" if added else "-") + line + "\n" for line in lines)
    if not content.endswith("\n"):
        hunk += "\\ No newline at end of file\n"
    return header + hunk


def turn_diff(payload):
    turn = payload["turn_id"]
    active = None
    latest = None
    changes = []
    matched = False
    if not payload.get("transcript_path"):
        raise ValueError("Codex did not supply a transcript path")
    with Path(payload["transcript_path"]).open(encoding="utf-8") as entries:
        for line in entries:
            record = json.loads(line)
            event = record.get("payload", {})
            kind = event.get("type")
            if record["type"] == "turn_context" or kind in ("task_started", "turn_started"):
                active = event.get("turn_id")
            if record["type"] != "event_msg" or event.get("turn_id", active) != turn:
                continue
            matched = True
            if kind == "turn_diff":
                latest = event["unified_diff"]
                changes.clear()
            elif kind in ("item_completed", "patch_apply_end"):
                item = event.get("item", {}) if kind == "item_completed" else event
                if kind == "item_completed" and item.get("type") not in ("FileChange", "file_change", "fileChange"):
                    continue
                if item.get("status") == "completed" or item.get("success") is True:
                    changes.extend(item["changes"].items())

    if not matched:
        raise ValueError(f"could not locate turn {turn} in the Codex transcript")
    if not changes:
        return latest or ""
    cwd = Path(payload["cwd"]).resolve()
    root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"],
                                        cwd=cwd, text=True).rstrip("\n"))
    return (latest or "") + "".join(file_patch(path, change, root, cwd) for path, change in changes)


def session_title(payload):
    if payload.get("session_title"):
        return payload["session_title"]
    session_id = payload.get("session_id")
    if not session_id:
        return None
    index = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "session_index.jsonl"
    title = None
    try:
        with index.open(encoding="utf-8") as entries:
            for line in entries:
                if session_id not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("id") == session_id:
                    title = record.get("thread_name") or title
    except (OSError, UnicodeError):
        pass
    return title


def main(payload, log, stream, record):
    command = os.environ.get("RVWR_BIN", "rvwr")
    diff = turn_diff(payload)
    if not diff:
        record_event(record, "skipped", "No recorded file edits")
        log("skip: no recorded file edits")
        return {}
    log(f"launch {command}: {len(diff.encode())} patch bytes")
    args = [command, "--repo", payload["cwd"], "--agent=Codex"]
    if payload.get("session_id"):
        args.append(f"--session-id={payload['session_id']}")
    args.append(f"--turn-id={record['turn']}")
    title = record["title"]
    if title:
        args.append(f"--session-title={title}")
    process = subprocess.run(
        args + ["--patch-file", "-"],
        input=diff,
        stdout=subprocess.PIPE,
        text=True,
        stderr=stream,
        env=dict(os.environ, RVWR_REVIEW_ID=record["id"], RVWR_REVIEW_STARTED=record["started"]),
    )
    log(f"rvwr exited {process.returncode}")
    verdicts = {0: "approved", 1: "changes_requested", 2: "cancelled"}
    if process.returncode not in verdicts:
        raise RuntimeError(f"rvwr exited with code {process.returncode}")
    review = json.loads(process.stdout)
    verdict = verdicts[process.returncode]
    if review["verdict"] != verdict:
        raise ValueError("rvwr verdict does not match its exit code")
    notice = f"rvwr review {record['id']} · {verdict.replace('_', ' ')}"
    if verdict == "changes_requested":
        return {
            "systemMessage": notice,
            "decision": "block",
            "reason": "Address the human review feedback, then stop for another review.\n"
            + json.dumps(review),
        }
    if verdict == "cancelled":
        return {"continue": False, "stopReason": "Human cancelled the rvwr review.", "systemMessage": notice}
    return {"systemMessage": notice}


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        if payload.get("hook_event_name") == "PostToolUse":
            print(json.dumps(response_hint(payload)))
            sys.exit(0)
        with open_log() as stream:

            def log(message):
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                print(stamp, payload.get("session_id"), payload.get("turn_id"), message, file=stream)

            record = dict(id=next_review_id(payload), started=datetime.now(timezone.utc).isoformat(),
                          agent="Codex", session=payload.get("session_id"), turn=payload.get("turn_id"),
                          repo=payload.get("cwd"), title=session_title(payload))
            log("Stop received")
            record_event(record, "observed")
            try:
                result = main(payload, log, stream, record)
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, subprocess.SubprocessError) as error:
                log(f"error: {error}")
                record_event(record, "failed", str(error))
                raise
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        reason = f"rvwr review failed: {error}. See {log_path()}"
        result = {"continue": False, "stopReason": reason, "systemMessage": reason}
    print(json.dumps(result))
