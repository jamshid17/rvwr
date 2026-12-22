import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / "integrations/codex/stop.py"


class CodexReviewIDTests(unittest.TestCase):
    def test_edit_hint_and_stop_share_one_id_per_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            transcript = root / "turn.jsonl"
            transcript.write_text(json.dumps({"type": "event_msg", "payload": {
                "type": "turn_diff", "turn_id": "turn",
                "unified_diff": "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
            }}) + "\n")
            cli = root / "mock-cli"
            cli.write_text("#!/bin/sh\ncat >/dev/null\n"
                           'echo "$RVWR_REVIEW_ID" > "$XDG_STATE_HOME/launched"\n'
                           '''echo '{"verdict":"approved"}'\n''')
            cli.chmod(0o700)

            def invoke(event, session="codex-session"):
                payload = dict(hook_event_name=event, session_id=session, turn_id="turn",
                               cwd=tmp, transcript_path=str(transcript))
                result = subprocess.run([sys.executable, HOOK], input=json.dumps(payload),
                                        env=dict(os.environ, XDG_STATE_HOME=tmp, RVWR_BIN=str(cli)),
                                        capture_output=True, text=True, check=True)
                return json.loads(result.stdout)

            def hinted_id(session="codex-session"):
                hint = invoke("PostToolUse", session)["hookSpecificOutput"]["additionalContext"]
                return re.search(r"rvwr open ([a-f0-9]{32})", hint)[1]

            first = hinted_id()
            self.assertEqual(hinted_id(), first)
            self.assertNotEqual(hinted_id("another-session"), first)
            self.assertIn(first, invoke("Stop")["systemMessage"])
            self.assertEqual((root / "launched").read_text().strip(), first)
            self.assertNotEqual(hinted_id(), first)
