#!/usr/bin/env python3
import re, subprocess, pathlib

def run(cmd, cwd=None):
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr

print("===== COMMIT =====")
code, out, err = run("git show --stat --format=fuller 4a12e290", cwd="/workspace/strataplus-backup")
print(out)
if err:
    print("ERR:", err)

print("===== COMMIT META =====")
code, out, _ = run("git log -1 --format='%H%n%s%n%an %ae%n%ci' 4a12e290", cwd="/workspace/strataplus-backup")
print(out)

p = pathlib.Path("/workspace/strataplus-backup/strataplus/SKIPPED.md")
if p.exists():
    print("===== SKIPPED.md (first 100 lines) =====")
    print("\n".join(p.read_text(errors="replace").splitlines()[:100]))

print("===== script config (first 220 matching lines) =====")
script = pathlib.Path("/workspace/strataplus-backup/sync.sh").read_text(errors="replace")
for i, line in enumerate(script.splitlines()[:250], 1):
    if re.search(r"(BRANCHES|SRC|DEST|FORK|REMOTE|OWNER|REPO|ARTIFACT|WORKTREE|GIT_DIR|PUSH|SOURCE)", line, re.I) and "TOKEN" not in line.upper():
        print(f"{i}: {line}")
