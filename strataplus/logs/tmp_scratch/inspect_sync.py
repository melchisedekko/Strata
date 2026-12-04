#!/usr/bin/env python3
import os, re, subprocess

def redact(s: str) -> str:
    tok = os.environ.get("GITHUB_TOKEN") or ""
    if tok:
        s = s.replace(tok, "[REDACTED]")
    s = re.sub(r"ghp_[A-Za-z0-9_]{20,}", "[REDACTED]", s)
    s = re.sub(r"github_pat_[A-Za-z0-9_]{20,}", "[REDACTED]", s)
    return s

def run(cmd, cwd="/workspace/strataplus-backup"):
    p = subprocess.run(cmd, cwd=cwd, shell=True, text=True, capture_output=True)
    out = p.stdout
    if p.stderr:
        out += "\nSTDERR:\n" + p.stderr
    print("======= $", cmd, "(exit", p.returncode, ") =======")
    print(redact(out).rstrip())
    print()

run("git log -1 --format=fuller e0aff881")
run("git show --stat --format=medium e0aff881")
run("git branch -a")
run("git ls-remote --heads origin")
run("find /workspace -maxdepth 3 -name .git -type d")
