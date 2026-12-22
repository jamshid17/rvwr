# rvwr

Review AI-generated code in a local browser before continuing. A Python CLI serves a dark PR-style diff viewer, waits for your verdict, and returns structured feedback to the calling agent.

## Install and run

Requires Python 3.10+ and Git. The backend uses Python's standard library; there are no runtime dependencies or frontend build steps.

Run directly from the checkout:

```sh
./rvwr --repo /path/to/git/project
```

For agent integrations, install into a virtual environment and add its binary directory to `PATH`:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
export PATH="$PWD/.venv/bin:$PATH"
rvwr --help
```

`make install` runs `python3 -m pip install .`; use `make install PYTHON=.venv/bin/python` to target a virtual environment. The installed `rvwr` command includes the browser UI and works outside this checkout. For editable development, use `.venv/bin/python -m pip install -e .`.

```sh
rvwr /path/to/git/project
rvwr --diff-mode staged
rvwr --diff-mode working --port 7734
rvwr --no-browser
```

`head` (default) shows tracked staged and unstaged changes relative to HEAD, plus non-ignored untracked files. `working` shows unstaged changes plus untracked files. `staged` shows only the index. An initial repository with no commits is supported. Review output under `.rvwr/` is excluded from diffs; also add `.rvwr/` to your project's `.gitignore`.

The CLI prints its local review URL to **stderr**, keeping **stdout** exclusively for one JSON review result. `--no-browser` lets you open the printed URL yourself. The port must be available; `--port 0` selects a free one. With no changes, rvwr records approval and exits immediately.

To review a patch prepared by another tool, run `rvwr --repo . --patch-file turn.patch`, or pipe it into `rvwr --repo . --patch-file -`. Supply a Git-style unified diff with `diff --git` file headers. Use a standard binary-difference summary for binary changes. Patch mode reads review content from the supplied data and saves the verdict in the selected repository. An empty patch produces an empty approval.

Run `rvwr status` from any directory to see all live reviews and the latest observation per agent, repository, and session. Use `rvwr status --session SESSION_ID` to narrow the list. Copy a pending review's ID into `rvwr open REVIEW_ID` to reopen its page. A stopped server appears as `unavailable`. The two commands read private records under `${XDG_STATE_HOME:-$HOME/.local/state}/rvwr/reviews/`; recording begins when the updated CLI or hook runs.

Codex and OpenCode record `observed` when the hook starts processing a completed turn, `skipped` for an empty turn, or `failed` with a reason. A session with no record has no observed hook event. Once the review opens, its state becomes `pending` until rvwr records the verdict.

## Reusable UI demo

Run `rvwr demo` (or `./rvwr demo` from the checkout) to serve three sample files at [http://127.0.0.1:8765/demo/](http://127.0.0.1:8765/demo/) and open the page. Paste that URL into another application on the same machine. Use `rvwr demo --no-browser` to serve without opening a browser, or `--port 8766` to choose another port. The server runs until you stop it with Ctrl+C. Restart it on the same port to reuse the URL. Refresh the page to pick up CSS and JavaScript edits from the checkout.

Click **Mark all read** to try **Approve** immediately, or add a comment and choose **Request changes**. Each verdict is shown in the preview and leaves the current layout, comments and read progress in place. **Reset demo** or a refresh starts fresh. Demo actions never update a real review, write a verdict, or send feedback to an agent.

## Review

The page header identifies the coding agent, session title when available, repository, and session ID. OpenCode supplies its session title directly. The Codex and Claude Code hooks use local session metadata when their Stop event omits the title. A manual launch is labeled **Manual review**. Other integrations can supply `--agent`, `--session-title`, and `--session-id`.

Select a file in the sidebar or press `Space` then `[` or `]` to move between files. `Space` is the leader key. Press it before `u` for **Unified** or `d` for **Split**. Move the cursor to every displayed diff line, including context lines, to unlock **Approve**. Visited rows brighten as the cursor lands on them. Rows skipped by a jump stay muted until visited. The two copies of a context line in Split count as one line. Opening a file places the cursor on its first line, or on its metadata for a binary or metadata-only change. rvwr saves a private draft as you review. Refresh the page or run `rvwr open REVIEW_ID` while the review is pending to restore visited lines, comments, unfinished feedback, layout, and cursor position. Drafts belong to one review and patch, and rvwr removes the server copy after a verdict.

With the diff focused, use `h` and `l` to move by character and `j` and `k` to move between lines. Use `w` for the next word, `e` for the end of a word, and `b` to move backward to a word start. Uppercase `W`, `E`, and `B` use whitespace boundaries. Use `0`, `^`, and `$` for the start, first nonblank character, and end of the line. Use `gg` and `G` for the first and last line in the active pane. Ctrl+D and Ctrl+U move half a page, and Ctrl+F and Ctrl+B move a full page. Arrow keys move the cursor, Page Up and Page Down move a full page, and Home and End go to the first and last diff lines. Press `Space` then `s` to switch panes in Split. Holding a movement key repeats at up to five moves per second. Individual key presses respond immediately.

Press `v` to select characters or `V` to select whole lines. Extend the selection with the movement keys, then press `Space` followed by `c` to open the editor above the selection. You can also drag across text and click **Comment on selection**. Split selections stay within one pane. To comment on one line, press `Space` then `c` with the cursor on it or click its `+` button. Use `Space` then `f` for a file comment. Added comments appear next to their target and in the sidebar. Select a sidebar comment's location to jump to it. Focus a **Remove** button and press `Space` then `x` to remove that comment. In the comment editor, Enter adds the comment, Shift+Enter inserts a newline, and Esc dismisses the editor. Use Ctrl+Enter or Cmd+Enter to submit a verdict.

With comments, **Request changes** (`Space` then `r`) is available at any coverage level. With no comments, **Approve** (`Space` then `a`) becomes available at full coverage. **Request with feedback** (`Space` then `Shift+R`) accepts overall feedback at any coverage level, with or without inline comments. **Cancel** (`Space` then `q`) is available throughout the review.

Results are written to `.rvwr/review.json` and unique timestamped files in `.rvwr/history/` before the CLI returns. The latest result is replaced atomically. Fields include `timestamp`, `verdict`, `summary_comment`, `line_comments`, `diff_stats`, and `read_coverage`. Line comments identify the file, old/new side, and one-based line number. File comments omit the line and side. Selection comments use `line` and `side` for the start and add a `range` object with `start_column`, `end_line`, `end_side`, `end_column`, and `view` (`unified` or `split`). Columns are zero-based Unicode code-point offsets and the end is exclusive.

| Exit code | Meaning |
| --- | --- |
| 0 | Approved, including no changes |
| 1 | Changes requested |
| 2 | Cancelled (also Ctrl-C) |
| 3 | CLI, Git, network, or persistence error |

Closing the browser tab does not submit a verdict. The CLI keeps waiting; reopen the URL or press Ctrl-C in its terminal.

## Agent integrations

### Codex CLI

Install rvwr on the `PATH` used to start Codex. Add the bundled plugin marketplace and install the plugin once for your Codex user:

```sh
codex plugin marketplace add /path/to/rvwr/integrations/codex
codex plugin add rvwr@rvwr-local
```

Run `codex plugin list --marketplace rvwr-local` to check whether rvwr is installed and enabled.

Follow hook activity with `tail -F "${XDG_STATE_HOME:-$HOME/.local/state}/rvwr/codex.log"`. Each invocation logs its session and turn IDs, whether it found edits, the local review URL when available, and any launch errors. If an edit turn produces no new `Stop received` entry, open `/hooks` in a fresh Codex session and check the rvwr Stop hook's trust status.

Use the full path to this checkout in place of `/path/to/rvwr`. Start Codex and use `/hooks` to review and trust rvwr's PostToolUse and Stop hooks. After a patch edit, PostToolUse asks Codex to include `rvwr open REVIEW_ID` in its final response. The command becomes usable when Stop opens the review. The verdict message also identifies the review. The plugin is user-installed and runs in all repositories; you can disable it from `/plugins` or remove it with `codex plugin remove rvwr@rvwr-local`.

At the end of each turn, the hook reads Codex's turn-scoped unified diff and opens rvwr for those changes only. Approval lets Codex finish. Requesting changes sends the review JSON back as a continuation prompt, and the next turn opens a fresh review. Cancellation stops the turn. If Codex does not expose a complete diff for that turn, the hook reports the issue instead of silently reviewing unrelated working-tree changes. See the [Codex hooks guide](https://learn.chatgpt.com/docs/hooks) and [plugin guide](https://developers.openai.com/plugins/build/plugins).

### Claude Code

Install the Python CLI and make sure `rvwr` is on the agent process’s `PATH`, then copy the adapter into the project you want to review:

```sh
mkdir -p .claude/hooks
cp /path/to/rvwr/integrations/claude-code/stop.py .claude/hooks/rvwr-stop.py
```

Merge the `Stop` entry from `integrations/claude-code/settings.json` into `.claude/settings.json`. Requires Python 3.10+. The sample allows a one-hour review; adjust the hook timeout as needed.

The adapter translates requested changes into Claude Code's `decision: "block"` response with the JSON feedback as the reason. Approval allows the turn to end. Cancellation or adapter failure returns `continue: false` to stop further work. After corrections, another Stop opens another review, including when `stop_hook_active` is true; the human controls the correction cycle. Claude Code still applies its own continuation limits and timeout rules. See the [official hooks reference](https://code.claude.com/docs/en/hooks#stop-decision-control).

### OpenCode v2

Copy `integrations/opencode/plugin.ts` to `~/.config/opencode/plugins/rvwr.ts` for all projects, or to `.opencode/plugins/rvwr.ts` for one project. Both `opencode` and `rvwr` must be on the server’s PATH. For a separately hosted foreground server, set `RVWR_OPENCODE_SERVER` to its URL in the server environment and configure its CLI authentication.

After a successful main-session turn, the plugin reads that turn’s snapshot diff from the OpenCode service. A change request sends your comments to the same session and starts a fresh review after the correction. Empty turns skip review. The adapter was exercised with OpenCode 2.4.1. Each session opens its own review, even while another session is waiting for a verdict. The session displays the local review URL after the completed turn. The link stays live until the review closes.

OpenCode snapshots cover eligible files under the session directory, including non-ignored untracked files up to 2 MiB. Concurrent writes to the same file can appear in the turn diff. Keep snapshots enabled and add `.rvwr/` to the repository’s ignore file. [OpenCode snapshot documentation](https://opencode.ai/docs/snapshots/)

Follow review launches, file counts, verdicts, and failures with `tail -f ~/.local/state/rvwr/opencode.log` (under `$XDG_STATE_HOME/rvwr` if set). The private log includes the local review URL so you can open a pending review if your browser does not appear.

### Other agents

Run `integrations/generic/review.sh /path/to/project` after an agent finishes editing and before accepting another request. Read stdout JSON even when exit status is 1 or 2. A post-commit hook cannot prevent the commit that already occurred; invoke rvwr before committing if you want that gate.

## Tests

```sh
make test
```

Tests use the standard-library `unittest` runner and cover real Git diffs, line numbering, quoted paths, long lines, unborn branches, diff modes, request validation, API authentication, concurrent submissions, output history, and subprocess CLI verdict flows. The subprocess browser/API flow test skips with an explicit reason when the environment prohibits localhost listeners. HTTP handler tests still exercise real HTTP request parsing and persistence using in-memory connections. The Claude Code adapter tests also run under `make test`.

## Current limits

The review covers a snapshot collected at launch. It does not lock the checkout or detect edits made while reviewing. Concurrent CLI invocations have independent histories but share the latest `review.json`. Work on one checkout with one active reviewer for now. Submodule changes are displayed as Git patch metadata; merge conflicts need resolving before relying on a review. No syntax highlighting or live diff refresh yet.

Everything is served locally without a CDN. The server binds only to `127.0.0.1`; API calls require a random capability carried in the review URL fragment. Keep that URL private. The server validates the browser's reported cursor visits against the diff snapshot.

## Backend layout

`src/rvwr/cli.py` handles the command line, `diff.py` collects and parses Git changes, `server.py` serves the review API, and `output.py` stores review results. Browser assets are packaged from `src/rvwr/web/`. `pyproject.toml` defines the installable `rvwr` command.
