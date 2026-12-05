#!/usr/bin/env python3
import os, subprocess
from pathlib import Path
token = os.environ.get('GITHUB_TOKEN') or ''
def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, shell=True, text=True, capture_output=True)
    out = p.stdout or ''
    err = p.stderr or ''
    if token:
        out = out.replace(token, '[REDACTED]')
        err = err.replace(token, '[REDACTED]')
    return p.returncode, out, err
def show(title, cmd, cwd=None):
    print('=' * 8, title, '=' * 8)
    code, out, err = run(cmd, cwd=cwd)
    print(out.rstrip())
    if err.strip():
        print('ERR:', err.rstrip())
    print('exit:', code)
    print()
backup = '/workspace/strataplus-backup'
show('ls-remote fork heads', 'git ls-remote --heads fork', backup)
show('local refs', 'git rev-parse refs/heads/strataplus-research refs/heads/strataplus-policy-local refs/heads/strataplus-pt12-measure refs/heads/main', backup)
show('cached fork refs', 'git rev-parse refs/remotes/fork/strataplus-research refs/remotes/fork/strataplus-policy-local refs/remotes/fork/strataplus-pt12-measure refs/remotes/fork/main refs/remotes/fork/feat/hlw-window12 refs/remotes/fork/feat/dsv41-engram-q5k', backup)
show('git fetch fork', "git fetch fork 2>&1 | sed 's#https://[^@]*@#https://[REDACTED]@#g'", backup)
print('=' * 8, 'all local branches across team repos', '=' * 8)
repos = [
    '/workspace/strata-src',
    '/workspace/Strata',
    '/workspace/scout',
    '/workspace/scout-local',
    '/workspace/policy-local',
    '/workspace/strata-policy',
    '/workspace/strata-plus',
    '/workspace/strata-bench',
    '/workspace/strataplus-backup',
]
fmt = '%(refname:short) %(objectname) %(objectname:short) %(committerdate:iso) %(subject)'
for r in repos:
    if not Path(r).exists():
        print(r + ': MISSING')
        continue
    print('-----', r, '-----')
    cmd = 'git worktree list; echo ---; git branch --format=' + repr(fmt)
    code, out, err = run(cmd, cwd=r)
    print(out.rstrip())
    if err.strip():
        print('ERR:', err.rstrip())
    print()
