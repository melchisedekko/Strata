#!/usr/bin/env python3
import os, subprocess, datetime, pathlib, re

def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, shell=True)
    return p.returncode, p.stdout, p.stderr

def sanitize(s):
    return re.sub(r"(ghp_|github_pat_|gho_|ghu_|ghs_)[A-Za-z0-9_]+", r"\\1[REDACTED]", s or "")

git_dirs = []
root = "/workspace"
for dirpath, dirnames, filenames in os.walk(root):
    base = os.path.basename(dirpath)
    if base in {".git", "node_modules", ".cache", "dist", "build", "out", "target", "coverage"}:
        dirnames[:] = []
        continue
    if dirpath.count(os.sep) - root.count(os.sep) > 4:
        dirnames[:] = []
        continue
    if ".git" in dirnames or os.path.isfile(os.path.join(dirpath, ".git")):
        git_dirs.append(dirpath)

print("=== GIT REPOS ===")
for d in sorted(set(git_dirs)):
    print(d)

print("=== LOCAL BRANCHES / WORKTREES ===")
for d in sorted(set(git_dirs)):
    rc, out, err = run(
        "git -C %s worktree list --porcelain 2>/dev/null; echo ---; git -C %s branch -avv --no-abbrev 2>/dev/null"
        % (d, d)
    )
    print("##", d)
    print(out)
    if err.strip():
        print("ERR:", sanitize(err)[:500])

print("=== REMOTE HEADS (fork) ===")
rc, out, err = run("git ls-remote https://github.com/melchisedekko/Strata.git refs/heads/*")
print(sanitize(out))
if err.strip():
    print("LS-REMOTE ERR:", sanitize(err)[:800])
print("ls-remote rc", rc)

print("=== TOP /workspace entries ===")
for p in sorted(pathlib.Path("/workspace").iterdir()):
    try:
        st = p.stat()
        mtime = datetime.datetime.fromtimestamp(st.st_mtime)
        kind = "DIR" if p.is_dir() else "FILE"
        print(f"  {p.name:40s} {kind} mtime={mtime.isoformat(timespec='seconds')}")
    except Exception as ex:
        print("  ", p, ex)
