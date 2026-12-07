#!/usr/bin/env python3
import pathlib, subprocess, json, os, re, time
from datetime import datetime

def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    return r.returncode, r.stdout, r.stderr

REPO = "/workspace/strataplus-backup"
SRC = "/workspace/strata-src"
PREV_HEAD = "a54eb8434406fe36e44a6be69cb68ce1c8c82d05"
NEW_HEAD = "676271d0317ecd8813cc5e518b666304e8f3a188"

# token-ish sanitizer
pat = re.compile(
    r"(ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|ghu_[A-Za-z0-9_]+|ghs_[A-Za-z0-9_]+|ghr_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)",
    re.IGNORECASE,
)
# also redact the unpublished-dataset name if it appears; keep generic
# We don't know the exact name here; the private patterns file has it. We'll avoid printing PRIV contents.

def sanit(s: str) -> str:
    return pat.sub("[REDACTED]", s)

print("===== local repo status =====")
for cmd in [
    ["git", "-C", REPO, "rev-parse", "--abbrev-ref", "HEAD"],
    ["git", "-C", REPO, "log", "-1", "--format=%H%n%ci%n%s%n%an"],
    ["git", "-C", REPO, "rev-parse", "HEAD"],
]:
    c, o, e = run(cmd)
    print(" ".join(cmd[-3:]), "->", sanit(o.strip()), (sanit(e.strip()) if e else ""))

print("\n===== commit vs previous (stat) =====")
c, o, e = run(["git", "-C", REPO, "diff", "--stat", PREV_HEAD, "HEAD"])
print(sanit(o))
if e: print("ERR", sanit(e))

print("===== name-status =====")
c, o, e = run(["git", "-C", REPO, "diff", "--name-status", PREV_HEAD, "HEAD"])
print(sanit(o))

print("===== commit message body =====")
c, o, e = run(["git", "-C", REPO, "log", "-1", "--format=%B"])
print(sanit(o))

print("===== confirm not a force (old head is ancestor) =====")
c, o, e = run(["git", "-C", REPO, "merge-base", "--is-ancestor", PREV_HEAD, "HEAD"])
print("ancestor_exit", c, "(0 means previous HEAD is ancestor = no force rewrite)")

# Branches in backup repo
print("\n===== local branches in backup repo =====")
c, o, e = run(["git", "-C", REPO, "branch", "-v"])
print(sanit(o))

# src git branches
print("===== strata-src branches =====")
if pathlib.Path(SRC).exists():
    c, o, e = run(["git", "-C", SRC, "branch", "-a", "-v"])
    print(sanit(o))
    c, o, e = run(["git", "-C", SRC, "status", "-sb"])
    print("status", sanit(o))
else:
    print("NO SRC")

# worktrees / other git repos under /workspace
print("\n===== workspace git repos / worktrees (top-level) =====")
c, o, e = run(["bash", "-lc", "ls -1 /workspace"])
print(o)
