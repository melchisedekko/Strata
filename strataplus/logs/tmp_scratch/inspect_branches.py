#!/usr/bin/env python3
import os, re, subprocess, pathlib

def run(cmd, cwd=None):
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout.strip(), r.stderr.strip()

# sanitize urls
def clean(s):
    s = re.sub(r"https://[^@\s]+@", "https://[REDACTED]@", s)
    tok = os.environ.get("GITHUB_TOKEN", "")
    if tok:
        s = s.replace(tok, "[REDACTED]")
    s = re.sub(r"(ghp_|gho_|ghu_|ghs_|github_pat_)[A-Za-z0-9_]+", "[REDACTED]", s)
    return s

known_local = {
    "scout-hfc-local",
    "strataplus-h1-hlang-local",
    "strataplus-h1-hlang-v2-local",
    "strataplus-policy-local",
    "strataplus-pt12-measure",
    "strataplus-research",
    "main",
    "feat/hlw-window12",
    "feat/dsv41-engram-q5k",
}

print("===== workspace git repos / worktrees =====")
# find git dirs (not descending huge trees too deep)
code, out, err = run("find /workspace -maxdepth 4 -name .git -o -name '*.git' 2>/dev/null | head -80")
print(out)

print("\n===== branches in likely source trees =====")
candidates = [
    "/workspace/strata-src",
    "/workspace/Strata",
    "/workspace/strataplus-backup",
    "/workspace/policy-local",
    "/workspace/policy-local/h1_worktree",
    "/workspace/scout-local",
]
# also discover
for line in out.splitlines():
    p = line.strip()
    if p.endswith("/.git"):
        candidates.append(str(pathlib.Path(p).parent))
    elif p.endswith(".git"):
        candidates.append(p)

seen = set()
new_branches = []
for repo in candidates:
    if repo in seen or not pathlib.Path(repo).exists():
        continue
    seen.add(repo)
    # is it a git repo?
    code, head, _ = run("git rev-parse --is-inside-work-tree 2>/dev/null; git rev-parse --abbrev-ref HEAD 2>/dev/null; git rev-parse HEAD 2>/dev/null", cwd=repo if not repo.endswith(".git") else None)
    # better:
    kw = repo if pathlib.Path(repo, ".git").exists() or pathlib.Path(repo).is_dir() and not repo.endswith(".git") else None
    gitdir_flag = ""
    cwd = repo
    if repo.endswith(".git") and pathlib.Path(repo).is_dir() and not pathlib.Path(repo, ".git").exists():
        gitdir_flag = f"--git-dir={repo}"
        cwd = "/tmp"
    code, br, err = run(f"git {gitdir_flag} branch -a --format='%(refname:short) %(objectname) %(committerdate:short)'", cwd=cwd)
    if code != 0:
        continue
    print(f"\n--- {repo} ---")
    for line in br.splitlines():
        print(" ", line)
        name = line.split()[0] if line.strip() else ""
        name = name.replace("origin/", "").replace("melchisedekko/", "")
        short = name
        if short.startswith("remotes/"):
            short = short.split("/", 2)[-1]
        base = short
        if not any(base == k or base.endswith("/"+k) or k in base for k in known_local):
            # filter common remotes
            skip_prefixes = ("origin/HEAD",)
            if base not in known_local and not base.startswith("origin/") or True:
                # classify
                bare = base
                for pref in ("origin/", "melchisedekko/", "Niko1221/", "upstream/"):
                    if bare.startswith(pref):
                        bare = bare[len(pref):]
                if bare not in known_local and bare not in ("HEAD",) and not bare.startswith("HEAD"):
                    new_branches.append((repo, line))

print("\n===== possible NEW branches (not in known set) =====")
# tighter filter
known = known_local | {
    "HEAD",
}
# also typical upstream branches that were already seen? only report local (non-remote) and unexpected remotes
printed = set()
for repo, line in new_branches:
    parts = line.split()
    name = parts[0]
    bare = name
    for pref in ("origin/", "melchisedekko/", "Niko1221/", "upstream/", "remotes/origin/", "remotes/"):
        if bare.startswith(pref):
            bare = bare[len(pref):]
    if bare in known_local or bare in ("HEAD",):
        continue
    key = (bare, parts[1] if len(parts)>1 else "")
    if key in printed:
        continue
    printed.add(key)
    print(f"  {repo}: {line}")
if not printed:
    print("  (none)")

print("\n===== ls-remote melchisedekko/Strata (heads only) =====")
# use git ls-remote without printing URL with token. GIT_ASKPASS or already configured remote?
code, out, err = run("git ls-remote --heads https://github.com/melchisedekko/Strata.git")
print(clean(out))
if err:
    print("ERR:", clean(err))

print("\n===== local remote heads of backup repo =====")
code, out, err = run("git remote -v && echo '---' && git ls-remote --heads origin", cwd="/workspace/strataplus-backup")
print(clean(out))
if err:
    print("ERR:", clean(err))
