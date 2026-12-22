"""Write the review URL and diagnostics to stderr and the JSON verdict to stdout."""

import argparse
import json
from pathlib import Path
import sys
import threading
import webbrowser

from . import demo, registry
from .diff import load, load_patch, GitError, statistics
from .output import timestamp, write
from .server import create_server, ReviewSession


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: error: {message}\n")


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["demo"]:
        parser = Parser(prog="rvwr demo", description="Open a reusable review with sample changes.")
        parser.add_argument("--port", type=int, default=8765, help="Localhost port (default: 8765, 0 chooses a free port)")
        parser.add_argument("--no-browser", action="store_true", help="Serve the demo without launching a browser")
        options = parser.parse_args(argv[1:])
        if not 0 <= options.port <= 65535:
            parser.error("port must be between 0 and 65535")
        return demo.serve(options.port, not options.no_browser)
    if argv[:1] in (["status"], ["open"]):
        action = argv[0]
        parser = Parser(prog="rvwr " + action)
        if action == "status":
            parser.add_argument("--session", help="Show reviews for one agent session ID")
        else:
            parser.add_argument("review_id")
        options = parser.parse_args(argv[1:])
        try:
            if action == "status":
                registry.status(options.session)
            else:
                registry.reopen(options.review_id)
            return 0
        except (OSError, ValueError) as error:
            print(f"rvwr: {error}", file=sys.stderr)
            return 3
    parser = Parser(prog="rvwr", epilog="Use rvwr status to list reviews, rvwr open ID to reopen one, or rvwr demo to preview the UI.", description="Review AI-generated code in a local browser.")
    parser.add_argument("repository", nargs="?", help="Git repository path")
    parser.add_argument("--repo", default=".", help="Git repository path (default: current directory)")
    parser.add_argument("--agent", help="Coding agent requesting review")
    parser.add_argument("--session-title", help="Session title displayed on the review page")
    parser.add_argument("--session-id", help="Session identifier displayed on the review page")
    parser.add_argument("--turn-id", help="Agent turn identifier")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--patch-file", help="Review a Git unified diff from this file, or - for stdin")
    source.add_argument("--diff-mode", choices=("head", "staged", "working"), default="head")
    parser.add_argument("--port", type=int, default=0, help="Localhost port; 0 chooses an available port")
    parser.add_argument("--no-browser", action="store_true", help="Print URL without opening a browser")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    record = None
    try:
        record = registry.new_record(args)
        repo = args.repository or args.repo
        if args.patch_file is None:
            root, files = load(repo, args.diff_mode)
        else:
            raw = sys.stdin.buffer.read() if args.patch_file == "-" else Path(args.patch_file).read_bytes()
            root, files = load_patch(repo, raw)
        record["repo"] = str(root)
        save = lambda result: write(root, result)
        if not files:
            result = {"timestamp": timestamp(), "verdict": "approved", "summary_comment": "No changes to review.",
                      "line_comments": [], "diff_stats": statistics(files), "read_coverage": 1.0}
            save(result)
        else:
            context = {"agent": args.agent or "Manual review", "session_title": args.session_title,
                       "session_id": args.session_id, "repository": str(root)}
            session = ReviewSession(files, save, context, review_id=record["id"])
            with create_server(session, args.port) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    url = f"http://127.0.0.1:{server.server_port}/#{session.token}"
                    registry.update(record, "pending", url=url)
                    print("Review changes:", url, file=sys.stderr, flush=True)
                    if not args.no_browser:
                        def open_browser():
                            try:
                                if not webbrowser.open(url):
                                    print("Open the review URL manually.", file=sys.stderr)
                            except (OSError, webbrowser.Error) as error:
                                print(f"Open the review URL manually: {error}", file=sys.stderr)
                        threading.Thread(target=open_browser, daemon=True).start()
                    session.done.wait()
                    result = session.result
                except KeyboardInterrupt:
                    result = session.cancel()
                finally:
                    server.shutdown()
                    worker.join()
            try:
                session.discard_draft()
            except OSError as error:
                print(f"Could not remove finished draft: {error}", file=sys.stderr)
        registry.update(record, result["verdict"] if files else "skipped")
        print(json.dumps(result))
        return {"approved": 0, "changes_requested": 1, "cancelled": 2}[result["verdict"]]
    except (OSError, GitError, ValueError) as error:
        if record:
            try:
                registry.update(record, "failed", reason=str(error))
            except OSError:
                pass
        print(f"rvwr: {error}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("rvwr: interrupted before review started", file=sys.stderr)
        return 2


def main():
    sys.exit(run())
