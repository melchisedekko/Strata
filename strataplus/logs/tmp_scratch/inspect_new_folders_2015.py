#!/usr/bin/env python3
import os, pathlib, time
from datetime import datetime, timezone, timedelta

ROME = timezone(timedelta(hours=1))
PREV = datetime(2026, 12, 7, 18, 21, 16, tzinfo=ROME)
prev_ts = PREV.timestamp()

# Top-level workspace dirs
root = pathlib.Path("/workspace")

# Known pre-existing team/workspace dirs from last run listing + notes
known_top = {
    "Strata", "a.html", "ag.html", "ag2.html", "b.zip", "biblio_e32", "biblio_km",
    "biblio_tools", "bios", "campi_operazionistici", "colibri", "commit2", "d.html",
    "det.txt", "dm.py", "fd.toml", "ggufhdr.py", "issues1.txt", "lic_rm", "llama.cpp",
    "llama_spec.md", "m.html", "mnemo-audit-report.md", "nat", "p.html", "pc",
    "pc-92d1625", "pc-e32091e", "pc_build.log", "pc_build2.log", "pi.html",
    "policy-local", "prime-criterion", "prs.txt", "pw", "q2b_index.json",
    "q4km_head.bin", "replay", "report-campi-monograph-deep-v1.1.md",
    "report-campi-operazionistici-tre-paper.md", "report-korselt-misses.md",
    "report-least-safe.md", "reviews-staging", "rocm-6.4.4.env", "rocm-hdr",
    "rocm64dl", "rv", "scout", "scout-local", "specu_rocm_install.log", "strata",
    "strata-bench", "strata-plus", "strata-policy", "strata-src", "strataplus-backup",
    "strataplus-sync.sh.safecopy", "t.html", "topics-in-search-design.md",
}

print("===== new or unknown top-level entries =====")
now_top = []
for p in sorted(root.iterdir(), key=lambda x: x.name):
    name = p.name
    # skip hidden
    try:
        st = p.stat()
    except OSError as e:
        print("  cannot stat", name, e)
        continue
    mtime = datetime.fromtimestamp(st.st_mtime, ROME)
    ctime = datetime.fromtimestamp(st.st_ctime, ROME)
    newish = st.st_mtime > prev_ts or st.st_ctime > prev_ts
    known = name in known_top or name.startswith(".")
    if not known:
        print(f"  UNKNOWN {p} type={'dir' if p.is_dir() else 'file'} mtime={mtime.isoformat()} ctime={ctime.isoformat()}")
    elif newish and p.is_dir():
        now_top.append((name, mtime, ctime, st.st_mtime, st.st_ctime))

print("\n===== known top-level dirs with mtime/ctime after previous run 18:21 CET =====")
for name, mtime, ctime, mt, ct in now_top:
    print(f"  {name} mtime={mtime.isoformat()} ctime={ctime.isoformat()}")

# Look one/two levels into team-relevant trees for NEW directories created after prev run
team_roots = [
    "/workspace/strata-bench",
    "/workspace/strata-policy",
    "/workspace/strata-plus",
    "/workspace/strata-src",
    "/workspace/strataplus-backup/strataplus",
    "/workspace/policy-local",
    "/workspace/scout",
    "/workspace/scout-local",
    "/workspace/Strata",
    "/workspace/strata",
    "/workspace/replay",
    "/workspace/lic_rm",
    "/workspace/pw",
]

print("\n===== new directories (ctime after 18:21) under team trees (depth<=3) =====")
new_dirs = []
for tr in team_roots:
    base = pathlib.Path(tr)
    if not base.exists():
        print(f"  missing {tr}")
        continue
    for dirpath, dirnames, filenames in os.walk(base):
        rel = os.path.relpath(dirpath, tr)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        # prune deep and heavy/cache dirs
        dirnames[:] = [d for d in dirnames if d not in {".git", ".venv", "venv", "node_modules", "__pycache__", ".cache", "build"}]
        if depth > 3:
            dirnames[:] = []
            continue
        try:
            st = os.stat(dirpath)
        except OSError:
            continue
        if st.st_ctime > prev_ts:
            ctime = datetime.fromtimestamp(st.st_ctime, ROME)
            mtime = datetime.fromtimestamp(st.st_mtime, ROME)
            new_dirs.append((dirpath, ctime, mtime, depth))

for d, ctime, mtime, depth in new_dirs:
    print(f"  {d} ctime={ctime.isoformat()} mtime={mtime.isoformat()} depth={depth}")
if not new_dirs:
    print("  none")

# Also: new files that look like artifact folders at workspace top created after prev
print("\n===== workspace top-level dirs by ctime (newest 20) =====")
dirs = []
for p in root.iterdir():
    if not p.is_dir() or p.name.startswith("."):
        continue
    try:
        st = p.stat()
    except OSError:
        continue
    dirs.append((st.st_ctime, p.name, datetime.fromtimestamp(st.st_ctime, ROME), datetime.fromtimestamp(st.st_mtime, ROME)))
for ct, name, ctime, mtime in sorted(dirs, reverse=True)[:20]:
    print(f"  {name} ctime={ctime.isoformat()} mtime={mtime.isoformat()}")

# check expected pre-existing mtime-churn dirs from last run
print("\n===== previously noted churn dirs =====")
for path in [
    "/workspace/lic_rm",
    "/workspace/pw",
    "/workspace/pw/c21",
    "/workspace/rocm-hdr",
    "/workspace/rocm-hdr/cudawhl",
    "/workspace/rocm-hdr/cudawhl/dl",
    "/workspace/rocm64dl",
    "/workspace/rocm64dl/debs",
    "/workspace/strata-bench",
    "/workspace/strata-bench/models",
    "/workspace/strataplus-backup",
]:
    p = pathlib.Path(path)
    if not p.exists():
        print(f"  MISSING {path}")
        continue
    st = p.stat()
    print(f"  {path} mtime={datetime.fromtimestamp(st.st_mtime, ROME).isoformat()} ctime={datetime.fromtimestamp(st.st_ctime, ROME).isoformat()} after_prev={st.st_mtime>prev_ts or st.st_ctime>prev_ts}")
