#!/usr/bin/env python3
"""Translate rvwr's result to Claude Code's Stop hook protocol."""
import json
import os
from pathlib import Path
import subprocess
import sys


def session_title(payload):
    if payload.get("session_title"):
        return payload["session_title"]
    session_id = payload.get("session_id")
    if not session_id:
        return None
    transcript = payload.get("transcript_path")
    if not transcript:
        return None
    custom = generated = None
    try:
        with Path(transcript).open(encoding="utf-8") as entries:
            for line in entries:
                if '"custom-title"' not in line and '"ai-title"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("sessionId") != session_id:
                    continue
                if record.get("type") == "custom-title":
                    custom = record.get("customTitle")
                elif record.get("type") == "ai-title":
                    generated = record.get("aiTitle")
    except (OSError, UnicodeError):
        pass
    return custom or generated


def main():
    payload = json.load(sys.stdin)
    repo = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd", ".")
    args = ["rvwr", "--repo", repo, "--agent=Claude Code"]
    if payload.get("session_id"):
        args.append(f"--session-id={payload['session_id']}")
    title = session_title(payload)
    if title:
        args.append(f"--session-title={title}")
    result = subprocess.run(args, stdout=subprocess.PIPE, text=True)
    if result.returncode not in (0, 1, 2):
        raise RuntimeError(f"rvwr failed with exit code {result.returncode}")
    review = json.loads(result.stdout)
    if review["verdict"] == "changes_requested":
        # Re-review after corrections, even when stop_hook_active is true. The human
        # controls whether another correction cycle is requested.
        print(json.dumps({"decision": "block", "reason": "Human review requested changes. Address this feedback, then stop for another review:\n" + json.dumps(review)}))
    elif review["verdict"] == "cancelled":
        print(json.dumps({"continue": False, "stopReason": "Human cancelled the rvwr review."}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"continue": False, "stopReason": f"rvwr review failed: {error}"}))
        sys.exit(0)
