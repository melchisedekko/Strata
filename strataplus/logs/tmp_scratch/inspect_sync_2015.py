#!/usr/bin/env python3
import pathlib, re

files = {
  "meta": pathlib.Path("/workspace/strataplus-backup/strataplus/logs/tmp_scratch/strataplus-sync-20261207-2015.meta"),
  "exit": pathlib.Path("/workspace/strataplus-backup/strataplus/logs/tmp_scratch/strataplus-sync-20261207-2015.exit"),
  "out": pathlib.Path("/workspace/strataplus-backup/strataplus/logs/tmp_scratch/strataplus-sync-20261207-2015.out"),
  "err": pathlib.Path("/workspace/strataplus-backup/strataplus/logs/tmp_scratch/strataplus-sync-20261207-2015.err"),
}
runlog = pathlib.Path("/workspace/strataplus-backup/.sync_runs.log")

pat = re.compile(
    r"(ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|ghu_[A-Za-z0-9_]+|ghs_[A-Za-z0-9_]+|ghr_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|xox[baprs]-[A-Za-z0-9-]+|(?:GITHUB_TOKEN|GH_TOKEN|TOKEN)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)

def sanitize(s: str) -> str:
    return pat.sub("[REDACTED]", s)

for name, p in files.items():
    print(f"===== {name} exists={p.exists()} size={p.stat().st_size if p.exists() else 0} =====")
    if p.exists():
        text = p.read_text(errors="replace")
        print(sanitize(text))
        print()

print("===== .sync_runs.log tail =====")
if runlog.exists():
    lines = runlog.read_text(errors="replace").splitlines()
    for line in lines[-8:]:
        print(sanitize(line))
