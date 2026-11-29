#!/usr/bin/env python3
import os, time, datetime
from pathlib import Path

cutoff = datetime.datetime(2026, 11, 29, 2, 17, 0)
cutoff_ts = cutoff.timestamp()
skip_prefixes = (
    "/workspace/strataplus-backup/.git/",
    "/workspace/strataplus-backup/strataplus/",
    "/workspace/browser-cdp/",
    "/workspace/screenshots/",
)
skip_parts = ("/.cache/", "/__pycache__/", "/.venv/", "/venv/", "/node_modules/")

print("=== paths newer than 2026-11-29 02:17 CET (filtered) ===")
hits = []
for root, dirs, files in os.walk("/workspace"):
    # prune
    dirs[:] = [d for d in dirs if d not in (".cache", "__pycache__", ".venv", "venv", "node_modules")
               and not (root == "/workspace/strataplus-backup" and d in (".git", "strataplus"))
               and not (root == "/workspace" and d in ("browser-cdp", "screenshots"))]
    for name in dirs + files:
        p = os.path.join(root, name)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            continue
        if st.st_mtime <= cutoff_ts:
            continue
        hits.append((st.st_mtime, p, "dir" if os.path.isdir(p) and not os.path.islink(p) else "file"))

hits.sort()
for ts, p, kind in hits[:300]:
    t = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{t} {kind} {p}")
print(f"--- total hits: {len(hits)} ---")

print("\n=== /workspace top-level mtimes ===")
for name in sorted(os.listdir("/workspace")):
    p = os.path.join("/workspace", name)
    try:
        st = os.lstat(p)
        t = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        print(f"{t} {'dir' if os.path.isdir(p) else 'file'} {p}")
    except FileNotFoundError:
        pass
