#!/usr/bin/env python3
import pathlib, re, os, subprocess

# quarantined / license lists from SKIPPED.md "this sync" section
p = pathlib.Path("/workspace/strataplus-backup/strataplus/SKIPPED.md")
text = p.read_text(errors="replace")
# last section
idx = text.rfind("### Rimossi in questo sync")
print("===== Rimossi in questo sync =====")
if idx >= 0:
    sect = text[idx:]
    print(sect)
    files = [ln.strip() for ln in sect.splitlines() if ln.strip().startswith("strataplus/") or ln.strip().startswith("bench/")]
    print("COUNT_REMOVED:", len(files))

# look for quarantine mention in logs or script side files
for cand in [
    "/workspace/strataplus-backup/strataplus/logs/tmp_scratch/strataplus-sync-20261205-0422.out",
    "/tmp/strataplus-sync-20261205-0422.out",
]:
    pp = pathlib.Path(cand)
    if pp.exists():
        print("===== ", cand, " =====")
        print(pp.read_text(errors="replace"))

# find quarantine listing if any sidecar
repo = pathlib.Path("/workspace/strataplus-backup")
for name in [".last_quarantine", ".quarantine", "QUARANTINE.md", "strataplus/QUARANTINE.md"]:
    pp = repo / name
    if pp.exists():
        print("FOUND", pp)

# grep SKIPPED / script comments around quarantine
# list datasets dirs
print("===== dataset dirs under common sources =====")
for root in ["/workspace/strata-src", "/workspace/Strata", "/workspace/strataplus-backup/strataplus"]:
    d = pathlib.Path(root)
    if not d.exists():
        continue
    print("ROOT", root)
    for sub in ["bench/strata-bench/datasets", "datasets", "strataplus/bench/strata-bench/datasets"]:
        sd = d / sub
        if sd.exists():
            for c in sorted(sd.iterdir()):
                print(" ", c.name, "DIR" if c.is_dir() else "FILE")

# top-level /workspace dirs modified since last run (after 02:19)
print("===== /workspace top-level mtimes since 2026-12-05 02:19 =====")
code = subprocess.run(
    "find /workspace -maxdepth 1 -mindepth 1 \( -type d -o -type l \) -printf '%T+ %p\\n' | sort",
    shell=True, capture_output=True, text=True)
print(code.stdout)

# new dirs under typical artifact parents after last run
print("===== new/changed artifact-ish dirs after 02:19 CET =====")
cmd = r"""find /workspace/strata-src /workspace/Strata /workspace/strataplus-backup/strataplus /workspace/policy-local /workspace/scout-local /workspace/strata-policy -maxdepth 3 -type d -newermt '2026-12-05 02:19:00' 2>/dev/null | head -80"""
code = subprocess.run(cmd, shell=True, capture_output=True, text=True)
print(code.stdout or "(none)")
