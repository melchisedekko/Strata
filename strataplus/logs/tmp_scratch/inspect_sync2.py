#!/usr/bin/env python3
import os, subprocess, re

token = os.environ.get("GITHUB_TOKEN") or ""

def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, shell=True, text=True, capture_output=True)
    out = p.stdout or ""
    err = p.stderr or ""
    if token:
        out = out.replace(token, "[REDACTED]")
        err = err.replace(token, "[REDACTED]")
    return p.returncode, out, err

def show(title, cmd, cwd=None):
    print("=" * 8, title, "=" * 8)
    code, out, err = run(cmd, cwd=cwd)
    print(out.rstrip())
    if err.strip():
        print("ERR:", err.rstrip())
    print("exit:", code)
    print()

backup = "/workspace/strataplus-backup"
src = "/workspace/strata-src"

show("backup log -1", "git log -1 --format=fuller && echo '---STAT---' && git show --stat --format= HEAD", backup)
show("backup remotes", "git remote -v && echo '---branches---' && git branch -vv && echo '---remote branches---' && git branch -r", backup)
show("commit files vs previous", "git diff --stat 87bdb71483a8d2af16e4a864ad00a1e835d1b0d3 HEAD && echo '---NAMESTATUS---' && git diff --name-status 87bdb71483a8d2af16e4a864ad00a1e835d1b0d3 HEAD", backup)
show("script BRANCHES and ARTIFACT bits", "grep -n -E 'BRANCHES|ARTIFACT|artifact|folder|SRC|WORKDIR|rsync' sync.sh | head -80", backup)
show("src local branches", "git branch -vv && echo '---all---' && git branch -a", src)
show("src worktrees", "git worktree list", src)
show("SKIPPED.md head", "head -80 strataplus/SKIPPED.md", backup)
