// OpenCode v2 adapter. See README.md for installation and integration limits.
import { Plugin } from "@opencode/plugin"
import { execFile, spawn } from "node:child_process"

import { randomUUID } from "node:crypto"
import { appendFile, mkdir, rename, rm, writeFile } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"
import { createInterface } from "node:readline"
import { promisify } from "node:util"

const execFileAsync = promisify(execFile)

const logDir = join(process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "rvwr")

async function log(message: string, privateOnly = false) {
  if (!privateOnly) console.info(`[rvwr] ${message}`)
  try {
    await mkdir(logDir, { recursive: true, mode: 0o700 })
    await appendFile(join(logDir, "opencode.log"), `${new Date().toISOString()} ${message}\n`, { mode: 0o600 })
  } catch (error) {
    console.error("[rvwr] Could not write diagnostic log:", error)
  }
}

type TurnFile = { file: string; patch: string; more?: boolean }
type Observation = { id: string; started: string; agent: string; repo: string; session: string; turn?: string; title?: string }

async function recordEvent(record: Observation, state: string, reason?: string) {
  const dir = join(logDir, "reviews")
  await mkdir(dir, { recursive: true, mode: 0o700 })
  const tmp = join(dir, record.id + "." + randomUUID() + ".tmp")
  try {
    await writeFile(tmp, JSON.stringify({ ...record, state, reason }), { mode: 0o600, flag: "wx" })
    await rename(tmp, join(dir, record.id + ".json"))
  } finally {
    await rm(tmp, { force: true })
  }
}

type Review = {
  verdict: "approved" | "changes_requested" | "cancelled"
  summary_comment: string
  line_comments: { file: string; line?: number; side?: string; comment: string }[]
}

export default Plugin.define({
  id: "rvwr",
  async setup(ctx) {
    const controller = new AbortController()
    const active = new Map<string, Promise<Review | undefined>>()

    const run = (record: Observation, patch: string) => new Promise<Review>((resolve, reject) => {
      const { session: sessionID, repo, title, turn } = record
      const args = ["--repo", repo, "--patch-file", "-", "--agent=OpenCode", `--session-id=${sessionID}`]
      if (title) args.push(`--session-title=${title}`)
      if (turn) args.push(`--turn-id=${turn}`)
      const child = spawn("rvwr", args, {
        env: { ...process.env, RVWR_REVIEW_ID: record.id, RVWR_REVIEW_STARTED: record.started },
        stdio: ["pipe", "pipe", "pipe"],
        signal: controller.signal,
      })
      // A detached OpenCode service can have a disconnected stderr.
      // Keep reading the child pipe even when there is no attached terminal.
      const diagnostics = createInterface({ input: child.stderr })
      diagnostics.on("line", line => {
        const reviewURL = /^Review changes: (http:\/\/127\.0\.0\.1:\d+\/#\w+)$/.exec(line)?.[1]
        void log(`${sessionID} ${line}`, Boolean(reviewURL))
        if (reviewURL) {
          void ctx.session.synthetic({
            sessionID,
            description: `Review changes: ${reviewURL}`,
            text: "A human review is ready in rvwr.",
            resume: false,
          }).catch(error => log(`${sessionID} could not display review link: ${error.message ?? error}`))
        }
      })
      let stdout = ""
      child.stdout.setEncoding("utf8")
      child.stdout.on("data", (data: string) => { stdout += data })
      child.on("error", reject)
      child.stdin.on("error", reject)
      child.stdin.end(patch)
      child.on("close", (code) => {
        if (code === null || code < 0 || code > 2) {
          reject(new Error(`rvwr exited with ${code}`))
          return
        }
        try { resolve(JSON.parse(stdout) as Review) } catch (error) { reject(error) }
      })
    })

    // Wait for an existing review before admitting more work for this session.
    const promptHook = await ctx.session.hook("prompt", async (event) => {
      await active.get(event.sessionID)?.catch(() => {})
    })
    const contextHook = await ctx.session.hook("context", async (event) => {
      await active.get(event.sessionID)?.catch(() => {})
    })

    void (async () => {
      const pendingUsers = new Set<string>()
      const turns = new Map<string, string>()
      const types = ["session.inbox.enqueued", "session.inbox.delivered", "session.inbox.cancelled",
        "session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"] as const
      for await (const event of ctx.event.subscribe({ types: [...types], signal: controller.signal })) {
        const { sessionID } = event.data
        if (event.type === "session.inbox.enqueued") {
          if (event.data.item.type === "user") pendingUsers.add(event.data.inboxID)
          continue
        }
        if (event.type === "session.inbox.cancelled") {
          pendingUsers.delete(event.data.inboxID)
          continue
        }
        if (event.type === "session.inbox.delivered") {
          if (pendingUsers.delete(event.data.inboxID) && !turns.has(sessionID)) {
            turns.set(sessionID, event.data.inboxID)
          }
          continue
        }
        const from = turns.get(sessionID)
        turns.delete(sessionID)
        if (event.type !== "session.execution.succeeded") continue
        const record: Observation = { id: randomUUID().replaceAll("-", ""), started: new Date().toISOString(),
          agent: "OpenCode", repo: ctx.location.directory, session: sessionID, turn: from }
        const prepare = async () => {
          const session = await ctx.session.get({ sessionID })
          if (session.parentID || session.location.directory !== ctx.location.directory) return
          record.title = session.title
          await recordEvent(record, "observed")
          if (!from) throw new Error("Missing turn boundary (plugin loaded during the turn)")
          const path = `/api/session/${encodeURIComponent(sessionID)}/diff?from=${encodeURIComponent(from)}&context=3`
          const server = process.env.RVWR_OPENCODE_SERVER
          const args = ["api", "get", path]
          if (server) args.push("--server", server)
          const { stdout } = await execFileAsync("opencode", args, {
            cwd: session.location.directory, signal: controller.signal, maxBuffer: 64 * 1024 * 1024,
          })
          const { data: diff }: { data: TurnFile[] } = JSON.parse(stdout)
          if (!Array.isArray(diff)) throw new Error("OpenCode did not return a turn diff")
          if (diff.some(file => file.more)) throw new Error("OpenCode truncated the turn diff")
          const files = diff.filter(file => !file.file.startsWith(".rvwr/"))
          await log(`${sessionID} turn ${from}: ${files.length} files`)
          if (!files.length) {
            await recordEvent(record, "skipped", "No recorded file edits")
            return
          }
          const patch = files.map(file => {
            if (!file.patch.startsWith("diff --git ")) throw new Error(`Missing patch for ${file.file}`)
            return file.patch.endsWith("\n") ? file.patch : file.patch + "\n"
          }).join("")
          return patch
        }
        const task = Promise.all([prepare(), active.get(sessionID)?.catch(() => {})]).then(async ([input]) => {
          if (!input) return
          await log(`${sessionID} launching review`)
          return run(record, input)
        })
        active.set(sessionID, task)
        void task.catch(async error => {
          await recordEvent(record, "failed", error.message ?? String(error))
          throw error
        }).finally(() => {
          if (active.get(sessionID) === task) active.delete(sessionID)
        }).then(async review => {
          if (review) await log(`${sessionID} ${review.verdict}`)
          if (review?.verdict === "changes_requested") {
            await ctx.session.prompt({
              sessionID,
              text: "Human review requested changes. Address this feedback, then finish for another review:\n" + JSON.stringify(review),
            })
          }
        }).catch((error) => {
          void log(`${sessionID} review failed: ${error.message ?? error}`)
        })
      }
    })().catch((error) => {
      if (!controller.signal.aborted) void log(`Event stream failed: ${error.message ?? error}`)
    })

    return async () => {
      controller.abort()
      await promptHook.dispose()
      await contextHook.dispose()
    }
  },
})
