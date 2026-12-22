# rvwr — AI Code Review Tool: Implementation Plan

> **Technology update:** The backend has been migrated to Python 3.10+ at the user’s request. The Go snippets and directory tree below are historical design notes. The current implementation uses standard-library Python modules under `src/rvwr/`, packaged via `pyproject.toml`; see `README.md` for current commands and layout. Product behavior and the review JSON contract are preserved.

## Goal

Build **`rvwr`** — a standalone Python CLI tool that intercepts after each AI agent request, opens a local browser-based PR-style diff viewer, and gates the agent from continuing until the human reviewer has:

1. Read every changed line (scroll-tracked enforcement)
2. Left a verdict: **Approve**, **Request Changes** (with optional line/file comments), or **Cancel**

The result is written to `.rvwr/review.json` in the project root and also piped back to the calling agent via stdout, allowing the agent to respond to feedback before generating more code.

---

## User Review Required

> [!IMPORTANT]
> The "require every line read" feature tracks scroll position via JavaScript. It cannot verify that the user actually *understood* the code — only that the scroll container reached every changed hunk. This is the intended behavior per your answer, but worth confirming before we build enforcement into the approval button.

> [!WARNING]
> Claude Code's `PostToolUse` hook fires *after* the tool completes and **cannot block** the tool. To make `rvwr` blocking in Claude Code, we must use the `Stop` hook (`PreToolUse` on the final response turn), or trigger it via a shell wrapper rather than a native hook. The plan below uses the `Stop` hook which fires at the end of each agent turn — this is the correct blocking point.

---

## Open Questions

> [!IMPORTANT]
> **Comment routing**: When the user requests changes with line comments, should `rvwr` output those comments in a structured format the agent can directly understand (e.g. JSON with file + line + message), or as plain text? The plan assumes **structured JSON** to maximize agent utility.

> [!NOTE]
> **Port selection**: The plan uses a random available port on `127.0.0.1`. Should it prefer a fixed port (e.g. `7734`) for easier browser bookmarking/debugging, with fallback to random? This can be a `--port` flag.

---

## Architecture Overview

```mermaid
sequenceDiagram
    participant Agent as Agentic Tool (opencode / Claude Code)
    participant Hook as Shell Hook / Plugin
    participant RVWR as rvwr (Go binary)
    participant Browser as Local Browser
    participant User as Human Reviewer

    Agent->>Hook: After each request (session.idle / Stop hook)
    Hook->>RVWR: exec rvwr [repo-path]
    RVWR->>RVWR: git diff HEAD (or staged)
    RVWR->>Browser: Open http://127.0.0.1:PORT
    Browser->>User: Show diff viewer UI
    User->>Browser: Scroll all hunks (read enforcement)
    User->>Browser: Approve / Request Changes / Cancel
    Browser->>RVWR: POST /finalize {verdict, comments}
    RVWR->>RVWR: Write .rvwr/review.json
    RVWR->>Hook: stdout: JSON result + exit code
    Hook->>Agent: Resumes with review context
```

---

## Proposed Changes

### Component 1 — Go CLI (`cmd/rvwr/main.go`)

#### [NEW] `main.go`

Entry point. Responsibilities:
- Parse flags (`--port`, `--diff-mode`, `--repo`)
- Run `git diff` to collect changed files
- Spin up embedded HTTP server on available port
- Open browser
- Block until `POST /finalize` received
- Write `.rvwr/review.json`
- Print structured JSON to stdout
- Exit with code `0` (approved), `1` (changes requested), `2` (cancelled)

```go
package main

import (
    "embed"
    "encoding/json"
    "flag"
    "fmt"
    "net"
    "net/http"
    "os"
    "os/exec"
    "runtime"
)

//go:embed web/*
var webFS embed.FS

func main() {
    port  := flag.Int("port", 0, "HTTP port (0 = random)")
    repo  := flag.String("repo", ".", "Path to git repo")
    flag.Parse()

    diff := runGitDiff(*repo)       // returns []FileDiff
    srv  := newServer(diff, *repo)  // sets up routes

    ln, _ := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", *port))
    url   := "http://" + ln.Addr().String()

    go openBrowser(url)
    go http.Serve(ln, srv)

    result := <-srv.done   // blocks until /finalize POST
    writeReviewFile(*repo, result)
    json.NewEncoder(os.Stdout).Encode(result)
    os.Exit(result.ExitCode())
}
```

---

### Component 2 — Git Diff Parser (`internal/diff/`)

#### [NEW] `parser.go`

Runs `git diff HEAD` (or `git diff --cached` for staged) and parses unified diff output into structured `FileDiff` objects:

```go
type Hunk struct {
    OldStart int
    NewStart int
    Lines    []DiffLine   // {Type: "add"|"del"|"ctx", Content, LineNo}
}

type FileDiff struct {
    OldPath string
    NewPath string
    Status  string   // "modified" | "added" | "deleted" | "renamed"
    Hunks   []Hunk
}
```

The parser uses Go's standard `bufio.Scanner` — no external deps.

---

### Component 3 — HTTP Server (`internal/server/`)

#### [NEW] `server.go`

Routes:
| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Serve `index.html` |
| `GET` | `/api/diff` | Return `[]FileDiff` as JSON |
| `POST` | `/api/finalize` | Receive verdict + comments, unblock main |

Request body for `/api/finalize`:
```json
{
  "verdict": "approved" | "changes_requested" | "cancelled",
  "summary_comment": "Optional overall comment",
  "line_comments": [
    {
      "file": "src/main.go",
      "line": 42,
      "side": "new",
      "comment": "This function is too long"
    }
  ],
  "read_coverage": 1.0
}
```

The server writes to a channel (`done chan ReviewResult`) that `main.go` blocks on.

---

### Component 4 — Web UI (`web/`)

Minimalist dark-mode PR viewer. Single HTML file with embedded CSS and JS — no external CDN deps (all inline or same-origin).

#### [NEW] `web/index.html`

**Layout (3-column, minimal):**

```
┌──────────────────────────────────────────────────────┐
│  rvwr                          [1/3 files read] [─]  │
├──────────────────────────────────────────────────────┤
│ FILE LIST        │  DIFF VIEWER              │ PANEL │
│                  │                            │       │
│ ● main.go  ██   │  @@ -10,5 +10,8 @@        │ Comm- │
│ ○ utils.go      │  - old line                │ ents  │
│ ○ go.mod        │  + new line                │       │
│                  │  + new line                │       │
│                  │  [+] Add comment           │       │
├──────────────────┴────────────────────────────┴───────┤
│  [Cancel]     [Request Changes ▾]     [Approve ✓]    │
└──────────────────────────────────────────────────────┘
```

**Key UI behaviors:**

1. **Read enforcement**: Each hunk has a `data-read="false"` attribute. An `IntersectionObserver` marks hunks as read when ≥80% visible. The Approve button is disabled until `readCoverage === 1.0`.

2. **Line comments**: Click `[+]` gutter icon on any `+`/`-`/context line → inline textarea appears → "Add" saves to local `comments[]` array. Comments appear in the right panel.

3. **Finalize flow**: On Approve/Request Changes/Cancel → `POST /api/finalize` with full payload → server responds with `{"ok": true}` → UI shows "Review submitted. You may close this tab."

4. **Progress indicator**: Top-right shows `[X/N files read]` and a thin progress bar.

**Design tokens (minimalist dark):**
```css
:root {
  --bg:       #0d0d0d;
  --surface:  #141414;
  --border:   #1f1f1f;
  --text:     #e0e0e0;
  --muted:    #555;
  --add:      #0d2b1a;
  --add-txt:  #3fb068;
  --del:      #2b0d0d;
  --del-txt:  #e05c5c;
  --accent:   #4f8ef7;
  --danger:   #e05c5c;
  --warn:     #f0a040;
}
```

No animations beyond subtle `transition: opacity 0.15s` on buttons. The aesthetic goal is **focused utility**, not decoration — like a terminal tool that happens to have a browser UI.

---

### Component 5 — Review Output (`internal/output/`)

#### [NEW] `output.go`

Writes `.rvwr/review.json`:
```json
{
  "timestamp": "2026-10-20T15:00:00Z",
  "verdict": "changes_requested",
  "summary_comment": "The error handling in parser.go needs work",
  "line_comments": [...],
  "diff_stats": {
    "files_changed": 3,
    "additions": 42,
    "deletions": 11
  },
  "read_coverage": 1.0
}
```

Also writes `.rvwr/history/` with timestamped snapshots for audit trail.

---

### Component 6 — Integration Configs

#### [NEW] `integrations/opencode/plugin.ts`

opencode plugin that hooks `session.idle` event:

```typescript
import { Plugin } from "@opencode/plugin"
import { execSync } from "child_process"

export default Plugin.define({
  id: "rvwr",
  async setup(ctx) {
    (async () => {
      for await (const event of ctx.event.subscribe()) {
        if (event.type === "session.idle") {
          try {
            const result = execSync("rvwr", { encoding: "utf8" })
            const review = JSON.parse(result)
            if (review.verdict === "changes_requested") {
              // Inject review feedback as next message
              await ctx.session.send(formatReviewFeedback(review))
            }
          } catch (e) {
            console.error("[rvwr]", e)
          }
        }
      }
    })()
  }
})
```

#### [NEW] `integrations/claude-code/settings.json`

Claude Code `Stop` hook (fires at end of each agent turn — blocks until exit):

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "rvwr --repo $CLAUDE_PROJECT_DIR"
          }
        ]
      }
    ]
  }
}
```

> [!NOTE]
> Claude Code's `Stop` hook runs the command and waits for it to exit before the agent considers the turn complete. `rvwr` exits only after the user submits their review — making it naturally blocking.

#### [NEW] `integrations/generic/git-hook.sh`

For any tool without native hook support — wrap via a git `post-commit` hook or call `rvwr` directly from a shell alias:

```bash
#!/bin/sh
# .git/hooks/post-commit  (or call directly)
rvwr --repo "$(git rev-parse --show-toplevel)"
EXIT=$?
if [ $EXIT -eq 1 ]; then
  echo "[rvwr] Changes requested. Review .rvwr/review.json"
  exit 1
fi
```

---

### Component 7 — Project Structure

```
rvwr/
├── cmd/rvwr/
│   └── main.go                  # CLI entry point
├── internal/
│   ├── diff/
│   │   └── parser.go            # git diff → []FileDiff
│   ├── server/
│   │   └── server.go            # HTTP routes + finalize channel
│   └── output/
│       └── output.go            # write .rvwr/review.json
├── web/
│   ├── index.html               # full UI (inline CSS+JS)
│   └── favicon.svg              # minimal icon
├── integrations/
│   ├── opencode/
│   │   └── plugin.ts
│   ├── claude-code/
│   │   └── settings.json
│   └── generic/
│       └── git-hook.sh
├── go.mod
├── go.sum
├── Makefile                     # build / install targets
└── README.md
```

---

## Verification Plan

### Automated Tests

```bash
# Unit test: diff parser
go test ./internal/diff/... -v

# Unit test: server routes
go test ./internal/server/... -v

# Integration test: full flow with simulated browser POST
go test ./cmd/rvwr/... -run TestFullFlow -v

# Build check
go build -o /tmp/rvwr ./cmd/rvwr
```

### Manual Verification

1. **In a git repo with staged/unstaged changes**, run `rvwr` — browser opens, diff renders correctly.
2. **Scroll test**: Approve button is disabled; scroll all hunks → button enables.
3. **Line comment**: Click gutter `[+]` on a line → comment saved → visible in right panel.
4. **Verdict flow**: Click Approve → UI confirms → `review.json` created → `rvwr` exits 0.
5. **Request Changes**: Exit code 1, `review.json` has `"verdict": "changes_requested"` + comments.
6. **opencode integration**: Install plugin → run opencode on a file edit → `rvwr` launches after agent response.
7. **Claude Code integration**: Add Stop hook → run Claude Code edit session → `rvwr` blocks before next turn.

---

## Implementation Order

| Step | Task | Notes |
|------|------|-------|
| 1 | `go mod init`, project scaffold | |
| 2 | `internal/diff/parser.go` | Core data model, testable in isolation |
| 3 | `internal/server/server.go` | Routes + blocking channel |
| 4 | `web/index.html` | Full UI with read enforcement |
| 5 | `cmd/rvwr/main.go` | Wire everything together |
| 6 | `internal/output/output.go` | Review file writing |
| 7 | Integration configs | opencode plugin + Claude Code hook |
| 8 | `Makefile` + `README.md` | Install docs |
| 9 | Tests + manual verification | |
