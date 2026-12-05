#!/usr/bin/env python3
import os, pathlib, subprocess

token = os.environ.get("GITHUB_TOKEN") or ""

def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, shell=True, text=True, capture_output=True)
    out = (p.stdout or "")
    err = (p.stderr or "")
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

for candidate in [
    "/workspace/strataplus-backup",
    "/workspace/strataplus-backup/strataplus",
    "/workspace/strata-src",
]:
    code, out, err = run(f"test -d {candidate}/.git && echo YES || echo NO")
    print(f"GITROOT {candidate}: {out.strip()}")

print()
show("workspace top", "ls -la /workspace | sed -n '1,80p'")
