#!/usr/bin/env python3
import pathlib, subprocess, os, re, time, json
from datetime import datetime, timezone, timedelta

ROME = timezone(timedelta(hours=1))
PREV_RUN_TS = datetime(2026, 12, 7, 18, 21, 16, tzinfo=ROME)
PREV_REMOTE = {
    "cursor/barco-chipstar-helper-2e61": "ee8ca5ac518f1d3b6f9abff7a13f7743eebdd7a5",
    "feat/dsv41-engram-q5k": "a02eddbb39cca91634d766b8b7415e281522e535",
    "feat/hlw-window12": "4cfe19b0bedfe0f95eda783f6bc1ed9ac44d1ef3",
    "main": "4cfe19b0bedfe0f95eda783f6bc1ed9ac44d1ef3",
    "strataplus-policy-local": "e467f6e2fd6f3cb8bcfd4bfba2d28c3105baa9fd",
    "strataplus-pt12-measure": "e441f3a1338075889b3b96132ae86ad8688263ce",
    "strataplus-research": "a54eb8434406fe36e44a6be69cb68ce1c8c82d05",
}
COVERED = {"strataplus-research", "strataplus-policy-local", "strataplus-pt12-measure"}
KNOWN_LOCAL = {
    "scout-hfc-local",
    "strataplus-h1-hlang-local",
    "strataplus-h1-hlang-v2-local",
}
# public remotes: no token in URL
FORK = "https://github.com/melchisedekko/Strata.git"
UPSTREAM = "https://github.com/Niko1221/Strata.git"

def run(cmd, cwd=None, timeout=120):
    r = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr

pat = re.compile(r"(ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|://[^/@]+:[^/@]+@)")

def sanit(s: str) -> str:
    return pat.sub("[REDACTED]", s)

def parse_ls_remote(text):
    heads = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        sha, ref = parts
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/"):]] = sha
    return heads

print("===== ls-remote fork (public, no token) =====")
c, o, e = run(["git", "ls-remote", "--heads", FORK])
print("exit", c)
if e:
    print("ERR", sanit(e))
fork_heads = parse_ls_remote(o)
for name in sorted(fork_heads):
    sha = fork_heads[name]
    prev = PREV_REMOTE.get(name)
    flag = ""
    if name not in PREV_REMOTE:
        flag = " **NEW BRANCH**"
    elif prev != sha:
        flag = f" MOVED from {prev[:8]}"
    else:
        flag = " unchanged"
    covered = " [covered]" if name in COVERED else " [not in script BRANCHES]"
    print(f"  {name} {sha}{covered}{flag}")

print("\nMissing from remote vs previous:", sorted(set(PREV_REMOTE) - set(fork_heads)))
print("New on remote:", sorted(set(fork_heads) - set(PREV_REMOTE)))

print("\n===== verify pushed SHAs =====")
research = fork_heads.get("strataplus-research")
print("research remote", research, "local 676271d0317ecd8813cc5e518b666304e8f3a188", "MATCH" if research == "676271d0317ecd8813cc5e518b666304e8f3a188" else "MISMATCH")
print("policy-local", fork_heads.get("strataplus-policy-local"), "expect e467f6e2... unchanged?", fork_heads.get("strataplus-policy-local") == PREV_REMOTE["strataplus-policy-local"])
print("pt12-measure", fork_heads.get("strataplus-pt12-measure"), "expect e441f3a1... unchanged?", fork_heads.get("strataplus-pt12-measure") == PREV_REMOTE["strataplus-pt12-measure"])
print("main", fork_heads.get("main"), "expect 4cfe19b0 untouched?", fork_heads.get("main") == PREV_REMOTE["main"])

print("\n===== ls-remote upstream Niko1221 (verify we did NOT push there) =====")
c, o, e = run(["git", "ls-remote", "--heads", UPSTREAM])
print("exit", c)
if e:
    print("ERR", sanit(e))
up_heads = parse_ls_remote(o)
# previous note: main 209be8e6, plus ci/intel-runner, hy4-flash-hpc, rel-02261e
print("upstream branch count", len(up_heads))
for name in sorted(up_heads):
    sha = up_heads[name]
    # highlight if any of our covered SHAs appeared on upstream
    mark = ""
    if sha == "676271d0317ecd8813cc5e518b666304e8f3a188":
        mark = " **HAS OUR NEW RESEARCH COMMIT — unexpected push?**"
    if name in COVERED:
        mark += " **upstream has covered branch name**"
    print(f"  {name} {sha}{mark}")

# local branches across likely worktrees
print("\n===== local branches in likely team repos =====")
candidates = []
for p in pathlib.Path("/workspace").iterdir():
    if (p / ".git").exists() or (p / ".git").is_file():
        candidates.append(p)
# also known nested
for extra in [
    "/workspace/policy-local/h1_worktree",
    "/workspace/scout-local",
    "/workspace/Strata",
    "/workspace/strata",
    "/workspace/strata-plus",
    "/workspace/strata-policy",
    "/workspace/strata-bench",
    "/workspace/scout",
]:
    pe = pathlib.Path(extra)
    if pe.exists() and extra not in [str(c) for c in candidates]:
        if (pe / ".git").exists() or pe.is_dir():
            candidates.append(pe)

seen_local = {}
for p in sorted(set(candidates), key=lambda x: str(x)):
    gitdir = p / ".git"
    if not gitdir.exists():
        continue
    c, o, e = run(["git", "-C", str(p), "for-each-ref", "--format=%(refname:short) %(objectname) %(HEAD)", "refs/heads"])
    if c != 0:
        print(f"  {p}: git failed {c} {sanit(e.strip())}")
        continue
    print(f"  REPO {p}")
    for line in o.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, sha = parts[0], parts[1]
        seen_local.setdefault(name, []).append((str(p), sha))
        known = ""
        if name in COVERED:
            known = " [covered]"
        elif name in KNOWN_LOCAL:
            known = " [known local-only]"
        elif name in ("main", "master"):
            known = " [main]"
        else:
            known = " [UNFAMILIAR?]"
        print(f"    {name} {sha}{known}")

# new local branch names not previously known
all_known = COVERED | KNOWN_LOCAL | {"main", "master"}
unfamiliar = sorted(n for n in seen_local if n not in all_known)
print("\nUnfamiliar local branch names:", unfamiliar or "none")

# SKIPPED.md head to confirm recurring quarantine
skipped = pathlib.Path("/workspace/strataplus-backup/strataplus/SKIPPED.md")
print("\n===== SKIPPED.md (first 80 lines, sanitized) =====")
if skipped.exists():
    text = skipped.read_text(errors="replace").splitlines()
    for line in text[:80]:
        print(sanit(line))
    print(f"... total lines {len(text)}")
