#!/usr/bin/env python3
import os, datetime, pathlib

cutoff = datetime.datetime(2026, 12, 6, 12, 22, 0)
roots = [
    "/workspace/strata-src",
    "/workspace/strata-policy",
    "/workspace/strata-bench",
    "/workspace/policy-local",
    "/workspace/scout-local",
    "/workspace/strata-plus",
    "/workspace/strata",
    "/workspace/Strata",
    "/workspace/llama.cpp",
]
# also check backup internals only at top of logs to see this run's log
print("=== PATHS NEWER THAN 2026-12-06 12:22 CET (dirs + notable files; skip .git and huge build trees) ===")
skip_parts = {".git", "node_modules", ".cache", "build", "dist", "out", "target", "coverage", "_deps", ".lake"}
found = 0
for root in roots:
    p = pathlib.Path(root)
    if not p.exists():
        print("MISSING", root)
        continue
    for dirpath, dirnames, filenames in os.walk(root):
        parts = set(pathlib.Path(dirpath).parts)
        if parts & skip_parts:
            dirnames[:] = []
            continue
        # prune deep build-ish
        base = os.path.basename(dirpath)
        if base.startswith("build") or base.endswith("_build_hip"):
            dirnames[:] = []
            continue
        try:
            st = os.stat(dirpath)
            mtime = datetime.datetime.fromtimestamp(st.st_mtime)
        except OSError:
            continue
        if mtime >= cutoff:
            print(f"DIR  {mtime.isoformat(timespec='seconds')}  {dirpath}")
            found += 1
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp)
                mtime = datetime.datetime.fromtimestamp(st.st_mtime)
            except OSError:
                continue
            if mtime >= cutoff:
                print(f"FILE {mtime.isoformat(timespec='seconds')}  {fp}")
                found += 1
print("count", found)

print("\n=== BACKUP RUN LOG / LAST SYNC ARTIFACTS ===")
logroot = pathlib.Path("/workspace/strataplus-backup")
for rel in [".sync_runs.log", "strataplus/logs/tmp_scratch"]:
    p = logroot / rel
    if p.is_file():
        st = p.stat()
        print(f"FILE {datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec='seconds')}  {p}")
    elif p.is_dir():
        entries = sorted(p.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)
        for e in entries[:20]:
            st = e.stat()
            print(f"  {datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec='seconds')}  {e.name}")
