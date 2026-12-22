"""Collect Git changes and parse unified patches into the browser's data model."""

import ast
import os
from pathlib import Path
import re
import subprocess


class GitError(RuntimeError):
    pass


def git(repo, *args, allowed=(0,)):
    result = subprocess.run(
        ["git", "-C", os.fspath(repo), *args],
        input=b"", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode not in allowed:
        raise GitError(result.stderr.decode("utf-8", "replace").strip() or f"git exited {result.returncode}")
    return result.stdout


def decode_path(value, strip_prefix=True):
    value = value.removesuffix("\t")
    if value.startswith('"'):
        # Git uses C-style byte escapes, including octal UTF-8 sequences.
        try:
            value = ast.literal_eval("b" + value).decode("utf-8", "replace")
        except (ValueError, SyntaxError):
            raise ValueError(f"Invalid quoted Git path: {value}") from None
    if strip_prefix:
        if value == "/dev/null":
            return ""
        if value.startswith(("a/", "b/")):
            return value[2:]
    return value


def new_file(**kwargs):
    return {"old_path": "", "new_path": "", "status": "modified", "binary": False, "hunks": [], **kwargs}


def parse(raw, strict=False):
    files = []
    current = hunk = None
    old = new = 0
    # Split only on LF: other Unicode line separators can be source content.
    for line in raw.decode("utf-8", "replace").split("\n"):
        if line.startswith("diff --git "):
            current = new_file()
            files.append(current)
            hunk = None
            header = line[len("diff --git "):]
            if header.startswith('"'):
                match = re.match(r'("(?:[^"\\]|\\.)*") (.*)$', header)
                if match:
                    current["old_path"] = decode_path(match[1])
                    current["new_path"] = decode_path(match[2])
            elif ' "b/' in header:
                before, after = header.rsplit(' "b/', 1)
                current["old_path"] = decode_path(before)
                current["new_path"] = decode_path('"b/' + after)
            elif " b/" in header:
                before, after = header.rsplit(" b/", 1)
                current["old_path"] = decode_path(before)
                current["new_path"] = decode_path("b/" + after)
            if strict and not (current["old_path"] and current["new_path"]):
                raise ValueError("Invalid Git diff paths")
            continue
        if current is None:
            continue
        if line.startswith("@@"):
            match = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if not match:
                raise ValueError(f"Invalid hunk header: {line}")
            old, new = map(int, match.groups())
            hunk = {"header": line, "old_start": old, "new_start": new, "lines": []}
            current["hunks"].append(hunk)
            continue
        if hunk is not None:
            if not line or line[0] not in "+- ":
                if strict and line and line != r"\ No newline at end of file":
                    raise ValueError("Unexpected content in patch hunk")
                continue
            entry = {"type": {"+": "add", "-": "del", " ": "ctx"}[line[0]], "content": line[1:]}
            if line[0] != "+":
                entry["old_line"] = old
                old += 1
            if line[0] != "-":
                entry["new_line"] = new
                new += 1
            hunk["lines"].append(entry)
            continue
        if line.startswith("index "):
            index = re.fullmatch(r"index ([0-9a-f]{4,64})\.\.[0-9a-f]{4,64}(?: [0-7]{6})?", line)
            if index:
                current["old_blob"] = index[1]
        elif line.startswith("--- "):
            current["old_path"] = decode_path(line[4:])
        elif line.startswith("+++ "):
            current["new_path"] = decode_path(line[4:])
        elif line.startswith("new file mode"):
            current["status"] = "added"
        elif line.startswith("deleted file mode"):
            current["status"] = "deleted"
        elif line.startswith("rename from "):
            current.update(status="renamed", old_path=decode_path(line[12:], False))
        elif line.startswith("rename to "):
            current["new_path"] = decode_path(line[10:], False)
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            current["binary"] = True
        elif strict and line and not line.startswith(("index ", "old mode ", "new mode ", "similarity index ", "dissimilarity index ")):
            raise ValueError("Unsupported Git patch metadata")
    return files


def attach_context(root, files):
    for file in files:
        blob = file.pop("old_blob", None)
        if not blob or not file["hunks"] or file["status"] in ("added", "deleted") or file["binary"]:
            continue
        try:
            raw = git(root, "cat-file", "blob", blob)
        except GitError:
            continue  # Imported patches may refer to a snapshot outside this repository.
        lines = raw.decode("utf-8", "replace").split("\n")
        if lines[-1] == "":
            lines.pop()
        gaps = []
        old_end = new_end = 0
        for hunk in file["hunks"]:
            old_lines = [line["content"] for line in hunk["lines"] if "old_line" in line]
            new_count = sum("new_line" in line for line in hunk["lines"])
            old = hunk["old_start"] - bool(old_lines)
            new = hunk["new_start"] - bool(new_count)
            if (old < old_end or old > len(lines) or old - old_end != new - new_end
                    or lines[old:old + len(old_lines)] != old_lines):
                break
            gaps.append({"old": old_end + 1, "new": new_end + 1, "lines": lines[old_end:old]})
            old_end, new_end = old + len(old_lines), new + new_count
        else:
            gaps.append({"old": old_end + 1, "new": new_end + 1, "lines": lines[old_end:]})
            if any(gap["lines"] for gap in gaps):
                file["gaps"] = gaps


def repository_root(repo):
    return Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel")).removesuffix("\n"))


def load_patch(repo, raw):
    root = repository_root(repo)
    if not raw:
        return root, []
    if not raw.startswith(b"diff --git ") or not raw.endswith(b"\n"):
        raise ValueError("Expected a complete Git unified diff")

    # Git validates hunk counts and extended headers without applying the patch.
    check = subprocess.run(["git", "apply", "--numstat", "-z", "-"],
                           cwd=root, input=raw, capture_output=True)
    if check.returncode:
        raise ValueError(check.stderr.decode("utf-8", "replace").strip())
    files = parse(raw, strict=True)
    if len(check.stdout.rstrip(b"\0").split(b"\0")) != len(files):
        raise ValueError("Unsupported or incomplete file diff")
    for file in files:
        for hunk in file["hunks"]:
            counts = re.match(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", hunk["header"])
            expected = tuple(int(count or 1) for count in counts.groups())
            actual = tuple(sum(side in line for line in hunk["lines"]) for side in ("old_line", "new_line"))
            if actual != expected:
                raise ValueError("Patch hunk line counts do not match header")
    attach_context(root, files)
    return root, files


def load(repo, mode="head"):
    if mode not in {"head", "staged", "working"}:
        raise ValueError(f"Invalid diff mode: {mode}")
    root = repository_root(repo)
    args = ["-c", "core.quotePath=true", "diff", "--full-index", "--no-ext-diff", "--no-textconv", "--no-color", "--find-renames", "--src-prefix=a/", "--dst-prefix=b/"]
    if mode == "staged":
        args.append("--cached")
    elif mode == "head":
        try:
            git(root, "rev-parse", "--verify", "HEAD")
            args.append("HEAD")
        except GitError:
            args.append(git(root, "hash-object", "-t", "tree", "--stdin").decode().strip())
    files = parse(git(root, *args, "--", ".", ":(exclude).rvwr"))
    if mode != "staged":
        names = git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".", ":(exclude).rvwr")
        for name_bytes in names.split(b"\0"):
            if not name_bytes:
                continue
            name = os.fsdecode(name_bytes)
            patch = git(root, "-c", "core.quotePath=true", "diff", "--no-index", "--no-ext-diff", "--no-textconv", "--no-color", "--", os.devnull, name, allowed=(0, 1))
            added = parse(patch) or [new_file()]
            for entry in added:
                entry.update(old_path="", new_path=name, status="added")
            files.extend(added)
    attach_context(root, files)
    return root, files


def statistics(files):
    counts = {"files_changed": len(files), "additions": 0, "deletions": 0}
    for file in files:
        for hunk in file["hunks"]:
            for line in hunk["lines"]:
                if line["type"] == "add":
                    counts["additions"] += 1
                elif line["type"] == "del":
                    counts["deletions"] += 1
    return counts
