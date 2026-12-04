#!/usr/bin/env python3
import os, re, subprocess, datetime
from pathlib import Path

def redact(s: str) -> str:
    tok = os.environ.get("GITHUB_TOKEN") or ""
    if tok:
        s = s.replace(tok, "[REDACTED]")
    s = re.sub(r"ghp_[A-Za-z0-9_]{20,}", "[REDACTED]", s)
    s = re.sub(r"github_pat_[A-Za-z0-9_]{20,}", "[REDACTED]", s)
    return s

known = {
    "scout-hfc-local": "7dd5cf18",
    "strataplus-h1-hlang-local": "4c4a7002",
    "strataplus-h1-hlang-v2-local": "560464ef",
}
covered = {
    "strataplus-research", "strataplus-policy-local", "strataplus-pt12-measure",
    "main", "feat/hlw-window12", "feat/dsv41-engram-q5k",
}

repos = [
    "/workspace/strataplus-backup",
    "/workspace/Strata",
    "/workspace/scout/Strata",
    "/workspace/strata-src",
]
print("======= LOCAL BRANCHES (non-covered / unexpected) =======")
for repo in repos:
    gitdir = Path(repo) / ".git"
    if not gitdir.exists():
        print(f"{repo}: no .git")
        continue
    p = subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(refname:short) %(objectname:short) %(committerdate:iso) %(subject)", "refs/heads"], text=True, capture_output=True)
    print(f"\n--- {repo} ---")
    for line in (p.stdout or "").splitlines():
        name = line.split()[0] if line.strip() else ""
        flag = ""
        if name in covered:
            flag = " [covered/upstream]"
        elif name in known:
            sha = line.split()[1] if len(line.split())>1 else ""
            flag = f" [already known, sha starts {known[name]}; now {sha}]"
        else:
            flag = " [NEW?]"
        print(redact(line) + flag)
    if p.stderr:
        print("STDERR:", redact(p.stderr))

print("\n======= WORKTREES =======")
for repo in repos:
    if not (Path(repo)/".git").exists():
        continue
    p = subprocess.run(["git", "-C", repo, "worktree", "list"], text=True, capture_output=True)
    print(f"--- {repo} ---")
    print(redact(p.stdout or p.stderr or ""))

print("======= /workspace top-level (mtime) =======")
for pth in sorted(Path("/workspace").iterdir()):
    try:
        st = pth.stat()
        mt = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        typ = "dir" if pth.is_dir() else "file"
        print(f"{mt} {typ} {pth.name}")
    except Exception as e:
        print("err", pth, e)
