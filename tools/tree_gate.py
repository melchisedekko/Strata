#!/usr/bin/env python3
"""Gate 0 of the tree-verify plan: does any tree window beat the chain this machine already runs?

    python tools/tree_gate.py serve.log [...] [--s-table FILE] [--expert-extra 0.30] [--p-lookup 0.90]

Input: the per-depth counters one run prints with STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1, one line per depth
(a --serve run prints them at the end of every request, a CLI run at the end of the run):

    strata serve: spec depth 3: tested 640 accepted 512 p=0.8000 rejected 128 runnerup 96 h=0.7500

p_i = accepted/tested at depth i: the MTP chain's acceptance of its (i+1)-th draft.
h_i = runnerup/rejected at depth i: when that draft was not the model's token, how often its runner-up was.
Both are summed over every such line in the input, so several requests (or several runs) pool.

Cost: s(T), the verify window's ms per round, from a file in .tree-notes/frozen_rx6800xt.txt's format - one
run per line, T1..Tk comma separated, an empty field (or a '-') where a run has no measurement.  The median
over the runs is the curve.  Beyond the file's length nothing is guessed: T stops there (kVerifyMaxT = 12).

The shapes, all priced on the same measured s(T) (TREE_PLAN.md sec. 5):
  chain        1 + (T-1) drafts, depth T-1;  E = 1 + p_1 + p_1 p_2 + ...
  dense tree   every node keeps two children (top-1 and runner-up), rows filled level by level in order of
               reach;  the path continues through a level only where a child it needs is in the window
  sparse tree  a spine (the MTP chain) of L drafts, plus a few sibling rows at chosen depths: a runner-up
               branch (a leaf: it earns its own token and nothing below it) or a lookup branch (its own
               continuation, p_L per token).  For each row budget T the best L and the best placement are
               searched; the chain is the L = T-1 case and the dense tree is not in this family.
  fork         the same family with a branch of more than one row (both sides chains: MTP runner-up, or a
               lookup draft, continued for k rows) - what TREE_PLAN.md sec. 5.3 calls "the strongest shape".
A tree's rows are different continuations, so their missed experts overlap less than a chain's: its window
costs s(T) + expert_extra x (s(T) - s(1)) (TREE_PLAN.md sec. 3), expert_extra default 0.30.

Output: expected tokens per round and ms/token for the best shape of each family, for every row budget up
to 12 with the shape it chose, the h a tree would need to tie the best chain, and Gate 0's verdict.
Nothing here is a measurement: it is the plan's arithmetic on measured inputs.

TRACE MODE (Stage 0b, .tree-notes/STAGE0B.md)

    python tools/tree_gate.py --trace serve.csv [...]

Input: the per-round CSV the engine writes with STRATA_SPEC_TRACE=<path> (src/program/generate.cpp), one line
per MTP-drafted verify round:

    request,p,T,a,ru_overlap,p1_0,p2_0,acc_0,ru_0,p1_1,p2_1,acc_1,ru_1,...

p1_j is the drafter's own probability for the draft at depth j, p2_j its runner-up's, acc_j whether the model
accepted that depth (1/0, -1 past the first rejection), ru_j whether the runner-up was the model's token at
the first rejected depth (1/0, -1 elsewhere).  '#' lines (the file's own header) are skipped.

This mode does not pool the rounds into one p/h curve: it replays them one at a time, because the sibling row
is placed per round, from that round's own probabilities (EAGLE-2 builds its tree from the drafter's
confidence; TREE_PLAN.md sec. 5.4 says the placement is a sort by (1-p_d)h_d, not a search).  Two policies:

  chain as run      every round as the trace recorded it: a + 1 tokens for s(T) milliseconds.
  runner-up row     if the least confident drafted depth of the round has p1 < theta (theta over
                    0.20..0.90), one sibling row holding the drafter's runner-up is added at that depth.
                    It earns one token exactly when the first rejection is at that depth and the runner-up
                    was the model's token (ru_j = 1), and nothing otherwise - a sibling that leaves the
                    spine is a leaf (TREE_PLAN.md sec. 5.4).  Two row budgets:
                      same   the window keeps T rows: the chain's deepest row makes room for the sibling
                             (a fully accepted window then gives up one committed token)
                      plus1  the window is T + 1 rows, priced at s(T + 1) (a round already at the 12-row
                             ceiling kVerifyMaxT cannot add one and stays a chain)
                    The sibling is a different continuation from the chain's rows, so its row carries the
                    expert-union penalty: extra x (s(T') - s(1)) / (T' - 1) for the one row it adds.

Cost: the same measured s(T) file (default .tree-notes/s_table_t12.txt, medians per column).  Round time =
s(T); the draft and the commit are left out of both arms (.tree-notes/STAGE0B.md section 6), which makes this
a comparison of row budgets, not a prediction of tok/s.

Output: the trace's own rates (rounds, T, accepted, how often the runner-up was right), the chain as run,
the two policies per theta, the best theta, and GO/NO-GO: GO means the best policy's ms/token is at least
3% below the chain as run's (--margin), i.e. a tree that would be worth its draft-walk kernel.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import statistics
import sys

K_MAX_T = 12   # kVerifyMaxT, include/strata/kernels/verify_kernels.hpp:23
DEF_S_TABLE = pathlib.Path(__file__).resolve().parent.parent / ".tree-notes" / "s_table_t12.txt"
TRACE_HEAD = 5   # request,p,T,a,ru_overlap; then 4 fields per drafted depth
DEF_GO_MARGIN = 0.03   # Stage 0b's gate: 3% fewer ms/token than the chain as run

_DEPTH = re.compile(r"spec depth\s+(\d+):\s*(.+)$")
_COUNT = re.compile(r"\b(tested|accepted|rejected|runnerup)\s+(\d+)")
_SUFFIX = re.compile(r"suffix drafts:\s*\d+ windows,\s*(\d+) of (\d+) drafts accepted")
_SUFFIX_CLI = re.compile(r"suffix drafts\s+\d+ windows, drafts accepted\s*(\d+) of (\d+)")
_PRIOR_P = 0.72   # nothing measured at all: the chat figure TREE_PLAN.md sec. 5.2 uses
_KEYS = ("tested", "accepted", "rejected", "runnerup")


def read_log(paths: list[str]) -> tuple[dict[int, list[int]], float | None]:
    """Per-depth tested/accepted/rejected/runner-up counts, summed over every line in the inputs."""
    acc: dict[int, list[int]] = {}
    suffix: list[float] = []
    for p in paths:
        text = sys.stdin.read() if p == "-" else pathlib.Path(p).read_text(errors="replace")
        for line in text.splitlines():
            for pat in (_SUFFIX, _SUFFIX_CLI):
                m = pat.search(line)
                if m and int(m.group(2)) > 0:
                    suffix.append(int(m.group(1)) / int(m.group(2)))
            m = _DEPTH.search(line)
            if not m:
                continue
            row = acc.setdefault(int(m.group(1)), [0, 0, 0, 0])
            for key, val in _COUNT.findall(m.group(2)):
                row[_KEYS.index(key)] += int(val)
    return acc, (statistics.median(suffix) if suffix else None)


def read_s_table(path: pathlib.Path) -> dict[int, float]:
    """One measured run per line, T1..Tk comma separated, empty (or '-') where that run has no measurement."""
    rows = []
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            rows.append([float(c) if c.strip() not in ("", "-") else None for c in line.split(",")])
    if not rows:
        raise SystemExit(f"{path}: no measurements")
    curve = {}
    for t in range(1, max(len(r) for r in rows) + 1):
        vals = [r[t - 1] for r in rows if len(r) >= t and r[t - 1] is not None]
        if vals:
            curve[t] = statistics.median(vals)
    missing = [t for t in range(1, max(curve) + 1) if t not in curve]
    if missing:
        raise SystemExit(f"{path}: no measurement for T{missing[0]}")
    return curve


class Curves:
    """p and h by depth, 1-based: depth d is the model's d-th token past the last accepted token."""

    def __init__(self, counts: dict[int, list[int]], prior_h: float) -> None:
        meas_p = {d + 1: ok / tested for d, (tested, ok, _r, _h) in counts.items() if tested > 0}
        meas_h = {d + 1: hit / rej for d, (_t, _o, rej, hit) in counts.items() if rej > 0}
        self.p: dict[int, float] = {}
        self.h: dict[int, float] = {}
        self.notes: list[str] = []
        p_last, h_last = _PRIOR_P, prior_h
        for d in range(1, K_MAX_T):
            p_last, h_last = meas_p.get(d, p_last), meas_h.get(d, h_last)
            self.p[d], self.h[d] = p_last, h_last
        if not meas_p:
            self.notes.append(f"no acceptance measured: p = {_PRIOR_P:.2f} at every depth")
        elif max(meas_p) < K_MAX_T - 1:
            self.notes.append(f"depth {max(meas_p) + 1}..{K_MAX_T - 1}: p carried from depth {max(meas_p)}")
        if not meas_h:
            self.notes.append(f"no runner-up measured (STRATA_MTP_TOP2 off?): h = {prior_h:.2f} at every depth")
        elif max(meas_h) < K_MAX_T - 1:
            self.notes.append(f"depth {max(meas_h) + 1}..{K_MAX_T - 1}: h carried from depth {max(meas_h)}")


def cost_chain(s: dict[int, float], t: int) -> float:
    return s[t]


def cost_tree(s: dict[int, float], t: int, extra: float) -> float:
    """The expert-union penalty: a tree's extra rows are different continuations, so they miss less overlap."""
    return s[t] + extra * (s[t] - s[1])


def _node(nodes: list, reach: list, depth: int, parent: int, prob: float) -> int:
    reach.append(reach[parent] * prob if parent >= 0 else 1.0)
    nodes.append((depth, parent, prob))
    return len(nodes) - 1


def expected_tokens(reach: list) -> float:
    """Rows whose token the model commits, summed over the paths that reach them (root included)."""
    return reach[0] + sum(reach[1:])


def chain(c: Curves, t: int) -> list:
    nodes, reach = [], []
    _node(nodes, reach, 0, -1, 1.0)
    for d in range(1, t):   # t - 1 drafts, at depth 1..t-1
        _node(nodes, reach, d, d - 1, c.p[d])
    return reach


def dense(c: Curves, t: int) -> list:
    """Top-2 at every node; the rows go to the children with the most reach, a level at a time."""
    nodes, reach = [], []
    _node(nodes, reach, 0, -1, 1.0)
    level, budget, depth = [0], t - 1, 0
    while budget > 0:
        depth += 1
        cand = []
        for i in level:
            sib = (1.0 - c.p[depth]) * c.h[depth]
            cand.append((reach[i] * c.p[depth], i, c.p[depth]))
            cand.append((reach[i] * sib, i, sib))
        cand.sort(key=lambda x: -x[0])
        level = [_node(nodes, reach, depth, par, pr) for _v, par, pr in cand[:budget]]
        budget -= len(level)
    return reach


def branch_prob(c: Curves, d: int, kind: str, j: int, q0: float, q: float) -> float:
    """The (j+1)-th token of a branch that leaves the spine at depth d, given the spine was rejected there.

    A runner-up branch's continuation is priced at the model's own p for each depth below it - optimistic,
    since the MTP would be drafting a token the model has not chosen yet, and the reason the tool reports a
    multi-row runner-up branch separately from a lookup one.
    """
    if kind == "lookup":
        return q0 if j == 0 else q
    return c.h[d] if j == 0 else c.p[min(d + j, K_MAX_T - 1)]


def sparse(c: Curves, t: int, spine: int, branch: tuple | None, q0: float, q: float) -> tuple[list, dict]:
    """A spine of `spine` drafts, one branch, and the rest of the row budget as runner-up leaves."""
    nodes, reach = [], []
    plan: dict = {"spine": spine, "branch": None, "leaves": []}
    _node(nodes, reach, 0, -1, 1.0)
    for d in range(1, spine + 1):
        _node(nodes, reach, d, d - 1, c.p[d])
    room, skip = t - 1 - spine, -1
    if branch is not None and branch[2] <= room:
        d, kind, rows = branch
        prev = d - 1
        for j in range(rows):
            pr = branch_prob(c, d, kind, j, q0, q)
            prev = _node(nodes, reach, d + j, prev, pr * (1.0 - c.p[d]) if j == 0 else pr)
        plan["branch"], skip = (d, kind, rows), d
        room -= rows
    # a runner-up leaf: it earns its own token and nothing below it
    order = sorted((d for d in range(1, spine + 1) if d != skip),
                   key=lambda d: -reach[d - 1] * (1.0 - c.p[d]) * c.h[d])
    for d in order[:room]:
        _node(nodes, reach, d, d - 1, (1.0 - c.p[d]) * c.h[d])
        plan["leaves"].append(d)
    plan["leaves"].sort()
    return reach, plan


def best_sparse(c: Curves, t: int, max_branch: int, q0: float, q: float) -> tuple[float, dict]:
    """The best spine, branch (up to max_branch rows) and leaf placement for this row budget."""
    best = (-1.0, {"spine": 0, "branch": None, "leaves": []})
    for spine in range(1, t):
        room = t - 1 - spine
        opts: list[tuple | None] = [None]
        for d in range(1, spine + 1):
            for kind in ("fork", "lookup"):
                for rows in range(1, min(max_branch, room) + 1):
                    opts.append((d, kind, rows))
        for br in opts:
            reach, plan = sparse(c, t, spine, br, q0, q)
            e = sum(reach)
            if e > best[0] + 1e-12:
                best = (e, plan)
    return best


def shape_text(plan: dict) -> str:
    parts = []
    if plan.get("spine"):
        parts.append(f"spine {plan['spine']}")
    if plan.get("branch"):
        d, kind, rows = plan["branch"]
        parts.append(f"{kind}@{d}" + (f"x{rows}" if rows > 1 else ""))
    if plan.get("leaves"):
        parts.append("top2@" + ",".join(str(d) for d in plan["leaves"]))
    return " + ".join(parts) if parts else "chain"


# ---- trace mode (Stage 0b): the rounds as they ran, replayed under a per-round sibling rule -------------------

def read_trace(paths: list[str]) -> list[dict]:
    """The rounds of a STRATA_SPEC_TRACE file, in the order they were written ('#' lines are its own header)."""
    out = []
    for p in paths:
        text = sys.stdin.read() if p == "-" else pathlib.Path(p).read_text(errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split(",")
            if len(fields) < TRACE_HEAD or (len(fields) - TRACE_HEAD) % 4:
                raise SystemExit(f"{p}:{n}: not a trace line: {len(fields)} fields, expected {TRACE_HEAD} + 4 a depth")
            try:
                head = [int(x) for x in fields[:TRACE_HEAD]]
                vals = [float(x) for x in fields[TRACE_HEAD:]]
            except ValueError:
                raise SystemExit(f"{p}:{n}: not a trace line: a field is not a number")
            depths = [(p1, p2, int(acc), int(ru)) for p1, p2, acc, ru in
                      (vals[i:i + 4] for i in range(0, len(vals), 4))]   # (p1, runner-up p2, accepted, runner-up right)
            out.append({"request": head[0], "p": head[1], "T": head[2], "a": head[3], "overlap": head[4],
                        "depths": depths})
    if not out:
        raise SystemExit("no trace lines in the input: run the engine with STRATA_SPEC_TRACE=<path> (STAGE0B.md)")
    return out


def window_ms(s: dict[int, float], t: int, extra: float, n_sib: int) -> float | None:
    """A round of `t` rows: the measured s(t), plus the expert-union penalty on `n_sib` rows that leave the chain."""
    if t not in s:
        return None
    if n_sib <= 0 or t < 2:
        return s[t]
    return s[t] + extra * (s[t] - s[1]) * float(n_sib) / float(t - 1)


def replay(rounds: list[dict], s: dict[int, float], theta: float, mode: str, extra: float) -> dict:
    """One policy over every round: the chain as it was drafted, or one runner-up row at the least sure depth."""
    tok = 0
    ms = 0.0
    added = paid = ceiling = 0
    for r in rounds:
        T, a, dep = r["T"], r["a"], r["depths"]
        tokens, t, n_sib = a + 1, T, 0
        if dep:
            j = min(range(len(dep)), key=lambda i: dep[i][0])   # the least confident drafted depth
            if dep[j][0] < theta:
                if mode == "plus1" and window_ms(s, T + 1, extra, 1) is None:
                    ceiling += 1   # a window already at the 12-row ceiling cannot add a row
                else:
                    n_sib, added = 1, added + 1
                    if j == a and dep[j][3] == 1:   # the first rejection is here and the runner-up was the model's
                        tokens += 1
                        paid += 1
                    if mode == "same":   # the chain's deepest row makes room (it was a token only if all were accepted)
                        if a == T - 1:
                            tokens -= 1
                    else:
                        t = T + 1
        tok += tokens
        w = window_ms(s, t, extra, n_sib)
        # (None cannot happen here: trace_main holds a curve for every T the trace used, and T + 1 only when it has one)
        ms += 0.0 if w is None else w
    n = len(rounds)
    return {"theta": theta, "mode": mode, "rounds": n, "added": added, "paid": paid, "ceiling": ceiling,
            "tokens": tok, "ms": ms, "tokens_per_round": tok / n if n else 0.0,
            "ms_per_token": ms / tok if tok else float("inf")}


def trace_main(a) -> int:
    curve = read_s_table(pathlib.Path(a.s_table))
    rounds = read_trace(a.trace)
    have = {r["T"] for r in rounds}
    missing = [t for t in sorted(have) if t not in curve]
    if missing:
        raise SystemExit(f"{a.s_table}: no measurement for T{missing[0]}, which the trace has")
    margin = a.margin if a.margin is not None else DEF_GO_MARGIN
    extra = a.expert_extra

    base_ms = sum(curve[r["T"]] for r in rounds)
    base_tok = sum(r["a"] + 1 for r in rounds)
    base_rate = base_ms / base_tok
    t_mean = statistics.fmean(r["T"] for r in rounds)
    a_mean = statistics.fmean(r["a"] for r in rounds)
    rej = [r for r in rounds if r["a"] < len(r["depths"])]
    hits = sum(1 for r in rej if r["depths"][r["a"]][3] == 1)
    p1_rej = [r["depths"][r["a"]][0] for r in rej]
    p2_rej = [r["depths"][r["a"]][1] for r in rej if r["depths"][r["a"]][1] >= 0.0]
    p1_all = [d[0] for r in rounds for d in r["depths"]]

    grid = []
    th = a.theta_min
    while th <= a.theta_max + 1e-9:
        grid.append(round(th, 4))
        th += a.theta_step
    rows = [replay(rounds, curve, th, mode, extra) for mode in ("same", "plus1") for th in grid]
    best = min(rows, key=lambda r: r["ms_per_token"])
    gain = 1.0 - best["ms_per_token"] / base_rate   # the fraction of ms/token the best policy takes off
    verdict = "GO" if gain >= margin else "NO-GO"

    per_depth = []   # where the value is: the first rejection by drafted depth
    for d in range(max((len(r["depths"]) for r in rounds), default=0)):
        here = [r for r in rej if r["a"] == d]
        if here:
            per_depth.append({"depth": d, "rounds": len(here),
                              "runnerup_right": sum(1 for r in here if r["depths"][d][3] == 1),
                              "mean_p1": statistics.fmean(r["depths"][d][0] for r in here)})

    if a.json:
        print(json.dumps({"rounds": len(rounds), "requests": len({r["request"] for r in rounds}),
                          "T_mean": t_mean, "accepted_mean": a_mean,
                          "baseline": {"ms": base_ms, "tokens": base_tok, "ms_per_token": base_rate},
                          "rejected_rounds": len(rej), "runnerup_right": hits,
                          "mean_p1": statistics.fmean(p1_all) if p1_all else 0.0,
                          "mean_p1_at_rejection": statistics.fmean(p1_rej) if p1_rej else 0.0,
                          "mean_p2_at_rejection": statistics.fmean(p2_rej) if p2_rej else -1.0,
                          "per_depth": per_depth, "policies": rows, "best": best,
                          "saved": gain, "go_margin": margin, "verdict": verdict,
                          "expert_extra": extra, "s": {str(k): v for k, v in curve.items()}}, indent=1))
        return 0

    print(f"trace: {len(rounds)} rounds from {len({r['request'] for r in rounds})} request(s); mean T {t_mean:.2f}, "
          f"mean accepted {a_mean:.2f} of T-1, mean draft p1 {statistics.fmean(p1_all) if p1_all else 0.0:.3f}")
    print(f"       {len(rej)} rounds ({100.0 * len(rej) / len(rounds):.1f}%) were rejected inside the drafts; "
          f"the runner-up was the model's token in {hits} of them (h {hits / len(rej) if rej else 0.0:.3f})")
    if p1_rej:
        print(f"       at the first rejection: mean p1 {statistics.fmean(p1_rej):.3f}, "
              f"mean runner-up p2 {statistics.fmean(p2_rej) if p2_rej else -1.0:.4f}"
              f"{' (not recorded)' if not p2_rej else ''}")
    if per_depth:
        print(f"       {'depth':>5s} {'rejected':>8s} {'ru right':>8s} {'h_j':>6s} {'p1':>6s}")
        for d in per_depth:
            print(f"       {d['depth']:5d} {d['rounds']:8d} {d['runnerup_right']:8d} "
                  f"{d['runnerup_right'] / d['rounds']:6.3f} {d['mean_p1']:6.3f}")
    print()
    print(f"chain as run: {base_tok / len(rounds):.3f} tokens/round, {base_rate:.1f} ms/token, "
          f"{1000.0 / base_rate:.1f} tok/s  ({base_ms:.0f} ms over {base_tok} tokens)")
    print()
    print(f"expert-union penalty +{100.0 * extra:.0f}% per row that leaves the chain; "
          f"a GO needs {100.0 * margin:.0f}% fewer ms/token than the chain as run")
    for mode, label in (("same", "same row budget"), ("plus1", "+1 row")):
        print()
        print(f"{label}: {'theta':>5s} {'added':>6s} {'paid':>5s} {'tok/round':>9s} {'ms/token':>9s} {'delta':>7s}")
        for r in (x for x in rows if x["mode"] == mode):
            print(f"{'':>15s} {r['theta']:5.2f} {r['added']:6d} {r['paid']:5d} {r['tokens_per_round']:9.3f} "
                  f"{r['ms_per_token']:9.1f} {100.0 * (r['ms_per_token'] / base_rate - 1.0):+6.1f}%"
                  + (f"  ({r['ceiling']} rounds at the 12-row ceiling)" if r["ceiling"] else ""))
    print()
    print(f"best: {best['mode']} budget, theta {best['theta']:.2f}  {best['tokens_per_round']:.3f} tokens/round, "
          f"{best['ms_per_token']:.1f} ms/token ({100.0 * (best['ms_per_token'] / base_rate - 1.0):+.1f}%), "
          f"the added row paid in {best['paid']} of {best['added']} rounds")
    print(f"Gate 0b: {verdict}   (GO needs >= {100.0 * margin:.0f}% fewer ms/token than the chain as run)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="*", help="server or CLI log(s), '-' for stdin")
    ap.add_argument("--trace", nargs="+", metavar="FILE",
                    help="STRATA_SPEC_TRACE CSV(s): replay the rounds under the per-round sibling rule (Stage 0b)")
    ap.add_argument("--theta-min", type=float, default=0.20, help="--trace: the theta grid's first value (0.20)")
    ap.add_argument("--theta-max", type=float, default=0.90, help="--trace: the theta grid's last value (0.90)")
    ap.add_argument("--theta-step", type=float, default=0.05, help="--trace: the theta grid's step (0.05)")
    ap.add_argument("--s-table", default=str(DEF_S_TABLE), help="measured s(T), .tree-notes format")
    ap.add_argument("--expert-extra", type=float, default=0.30,
                    help="tree window's expert-union penalty, a fraction of what its rows cost (default 0.30)")
    ap.add_argument("--p-lookup", type=float, default=None,
                    help="P(a lookup draft's first token is the model's); default: the run's suffix rate, else 0.90")
    ap.add_argument("--p-lookup-chain", type=float, default=0.85, help="a lookup branch's continuation, per token")
    ap.add_argument("--max-branch-rows", type=int, default=4,
                    help="rows the best branch may spend (1: leaves only, no fork)")
    ap.add_argument("--h-prior", type=float, default=0.0, help="h where none was measured")
    ap.add_argument("--margin", type=float, default=None,
                    help="the gate's margin: --trace 0.03 fewer ms/token, a log 0.10 more tokens")
    ap.add_argument("--json", action="store_true", help="the numbers as JSON")
    a = ap.parse_args()

    if a.trace:   # Stage 0b: round by round, from the trace
        return trace_main(a)
    if not a.logs:
        raise SystemExit("nothing to read: name a log, or --trace FILE (see the docstring)")
    if a.margin is None:
        a.margin = 0.10
    counts, suffix_rate = read_log(a.logs)
    if not counts:
        raise SystemExit("no 'spec depth' lines in the input: run with STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1")
    curve = read_s_table(pathlib.Path(a.s_table))
    if max(curve) < 2:
        raise SystemExit(f"{a.s_table}: the curve needs at least T1 and T2")
    q0 = a.p_lookup if a.p_lookup is not None else (suffix_rate if suffix_rate is not None else 0.90)
    c = Curves(counts, a.h_prior)
    tmax = min(K_MAX_T, max(curve))
    br_max = max(1, a.max_branch_rows)

    rows, chain_best = [], (1e9, 0, 0.0)   # ms/token, T, E
    for t in range(1, tmax + 1):
        if t > 1:
            e_ch, e_de = expected_tokens(chain(c, t)), expected_tokens(dense(c, t))
            e_sp, plan_sp = best_sparse(c, t, 1, q0, a.p_lookup_chain)
            e_fk, plan_fk = best_sparse(c, t, br_max, q0, a.p_lookup_chain)
        else:
            e_ch = e_de = e_sp = e_fk = 1.0
            plan_sp = plan_fk = {"spine": 0, "branch": None, "leaves": []}
        ct, st = cost_chain(curve, t), cost_tree(curve, t, a.expert_extra)
        rows.append({"T": t, "s_ms": curve[t], "s_tree_ms": st,
                     "chain": {"E": e_ch, "ms_per_token": ct / e_ch},
                     "dense": {"E": e_de, "ms_per_token": st / e_de},
                     "sparse": {"E": e_sp, "ms_per_token": st / e_sp, "shape": shape_text(plan_sp), **plan_sp},
                     "fork": {"E": e_fk, "ms_per_token": st / e_fk, "shape": shape_text(plan_fk), **plan_fk}})
        if ct / e_ch < chain_best[0]:
            chain_best = (ct / e_ch, t, e_ch)

    best = {k: min((r for r in rows if r["T"] > 1), key=lambda r: r[k]["ms_per_token"])
            for k in ("dense", "sparse", "fork")}

    def break_even(shape: str, t: int) -> float | None:
        """The h every depth would need (the measured one where it is higher) to tie the best chain."""
        if t < 2:
            return None
        saved = dict(c.h)

        def ms_per_token(h0: float) -> float:
            for d in c.h:
                c.h[d] = max(saved[d], h0)
            e = (expected_tokens(dense(c, t)) if shape == "dense"
                 else best_sparse(c, t, br_max, q0, a.p_lookup_chain)[0])
            return cost_tree(curve, t, a.expert_extra) / e

        try:
            if ms_per_token(1.0) > chain_best[0]:
                return None
            lo, hi = 0.0, 1.0
            for _ in range(40):
                mid = 0.5 * (lo + hi)
                lo, hi = (mid, hi) if ms_per_token(mid) > chain_best[0] else (lo, mid)
            return hi
        finally:
            c.h.clear()
            c.h.update(saved)

    gate = {"chain": {"T": chain_best[1], "E": chain_best[2], "ms_per_token": chain_best[0]}}
    for name in ("dense", "sparse", "fork"):
        r = best[name]
        gain = r[name]["E"] / chain_best[2] - 1.0
        gate[name] = {"T": r["T"], "shape": r[name].get("shape", "dense 2-ary"), "E": r[name]["E"],
                      "ms_per_token": r[name]["ms_per_token"], "tokens_gain": gain,
                      "faster": r[name]["ms_per_token"] < chain_best[0]}
        gate[name]["go"] = bool(gain > a.margin and gate[name]["faster"])
    be = {"dense@12": break_even("dense", tmax), "sparse@12": break_even("sparse", tmax),
          "dense@chainT": break_even("dense", chain_best[1]),
          "sparse@chainT": break_even("sparse", chain_best[1])}
    verdict = "GO" if (gate["sparse"]["go"] or gate["dense"]["go"]) else "NO-GO"

    if a.json:
        print(json.dumps({"p": {str(k): v for k, v in c.p.items()}, "h": {str(k): v for k, v in c.h.items()},
                          "s": {str(k): v for k, v in curve.items()}, "rows": rows, "gate": gate,
                          "break_even_h": be, "verdict": verdict, "notes": c.notes, "p_lookup": q0,
                          "expert_extra": a.expert_extra}, indent=1))
        return 0

    for n in c.notes:
        print(f"note: {n}")
    src = "the run's suffix rate" if a.p_lookup is None and suffix_rate is not None else "assumed"
    print(f"measured: {sum(r[0] for r in counts.values())} tested drafts over depth 0..{max(counts)}; "
          f"p_lookup {q0:.3f} ({src}), expert-union penalty +{100.0 * a.expert_extra:.0f}%")
    print(f"{'depth':>5s} {'tested':>8s} {'p_i':>6s} {'reject':>8s} {'h_i':>6s}")
    for d in range(1, tmax):
        tested, _ok, rej, _hit = counts.get(d - 1, [0, 0, 0, 0])
        print(f"{d:5d} {tested:8d} {c.p[d]:6.3f} {rej:8d} {c.h[d]:6.3f}")
    print()
    print(f"{'T':>3s} {'chain E':>8s} {'ms/tok':>7s} | {'dense E':>8s} {'ms/tok':>7s} | "
          f"{'sparse E':>8s} {'ms/tok':>7s}  best sparse shape")
    for r in rows:
        print(f"{r['T']:3d} {r['chain']['E']:8.3f} {r['chain']['ms_per_token']:7.1f} | "
              f"{r['dense']['E']:8.3f} {r['dense']['ms_per_token']:7.1f} | "
              f"{r['sparse']['E']:8.3f} {r['sparse']['ms_per_token']:7.1f}  {r['sparse']['shape']}")
    print()
    print(f"best chain: T{gate['chain']['T']}  {gate['chain']['E']:.3f} tokens, "
          f"{gate['chain']['ms_per_token']:.1f} ms/token, {1000.0 / gate['chain']['ms_per_token']:.1f} tok/s")
    for name, label in (("dense", "best dense tree"), ("sparse", "best sparse tree"), ("fork", "best fork")):
        g = gate[name]
        print(f"{label}: T{g['T']}  {g['shape']}  {g['E']:.3f} tokens, {g['ms_per_token']:.1f} ms/token, "
              f"{1000.0 / g['ms_per_token']:.1f} tok/s  ({'+' if g['tokens_gain'] >= 0 else ''}"
              f"{100.0 * g['tokens_gain']:.0f}% tokens, {'faster' if g['faster'] else 'slower'} than the chain)")
    print()
    for k, v in be.items():
        print(f"break-even h ({k}): " + ("impossible" if v is None else f"{100.0 * v:.0f}%"))
    print()
    print(f"Gate 0: {verdict}   (GO needs a tree {100.0 * a.margin:.0f}% ahead on tokens AND cheaper per token; "
          f"the fork arm additionally has to clear the best chain on ms/token)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
