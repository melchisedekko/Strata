# STAGE0 — what to run for the tree gate, and how to read it

Status: the instrument and the arithmetic are written (`src/core/mtp.cpp`, `src/program/generate.cpp`,
`tools/tree_gate.py`); neither was built nor run for this note. Every number below is a *model* input, and
none of it is a measurement of this card beyond `s(T)` in `.tree-notes/s_table_t12.txt`.

Stage 0 answers one question and stops: **can any tree shape — dense or sparse, with or without a lookup
branch — commit more tokens per millisecond than the best plain `--spec` chain on this machine?** If not,
no tree kernel is written. `TREE_PLAN.md` §5.3-§5.5 is the argument that the answer is very likely no; Stage
0 turns it into the measured answer.

## 1. What the run has to measure

Two per-depth rates, from the drafter's own head:

* **`p_i`** — of the windows that reached depth `i`, the fraction whose `(i+1)`-th draft was the model's
  token. This is the MTP chain's acceptance curve, and §5.4 needs it per depth, not averaged: whether a
  sibling row can pay depends on where the curve falls off, not on its mean.
* **`h_i`** — of the windows whose draft at depth `i` was *not* the model's token, the fraction where the
  drafter's runner-up was. That is the whole value of a top-2 branch, and it has never been measured in
  this tree (`record_top2` had no caller).

Both come out of the same counters the engine already keeps, now that the runner-up is recorded (see §4).

## 2. The commands

The engine is the H-LW binary this branch builds (`strata-dsv41`; the app's launcher runs the same flags
through `strata launch`). Two arms, the same prompts, greedy, no penalties, no `STRATA_SPEC_PROB`:

```sh
# arm A — the wide H-LW window this machine runs
STRATA_SPEC_COST=1 STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1 \
  strata-dsv41 <model pack args> --serve \
    --spec 12 --mtp-max-t 4 --kv-grow --aux-cpus auto \
  2> serve-a.log

# arm B — the narrow window, the one §5.2 says is the real competitor
STRATA_SPEC_COST=1 STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1 \
  strata-dsv41 <model pack args> --serve \
    --spec 4 --mtp-max-t 4 --kv-grow --aux-cpus auto \
  2> serve-b.log
```

or through the terminal, which passes the environment through and writes the engine's stderr to its own
log (`strata launch --status` names the run):

```sh
STRATA_SPEC_COST=1 STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1 \
  strata launch --family deepseek41 --model ist-das-2.00bpw --yes --no-tui \
    --spec 12 --mtp-max-t 4 --kv-grow --aux-cpus auto
```

Workload, per arm: one greedy chat prompt set and one code prompt set, enough requests that the deepest
depth has a few hundred tested drafts (the counter is per request and the tool sums them, so ten or twenty
requests of a few hundred tokens each is enough). Keep sampling at temperature 0 / top-k 1 — every count
here is an exact-match count. Leave `--spec-min-p` at 0 and `--suffix-draft 0`: a suffix window's rows are
not MTP drafts and are skipped by these counters (`generate.cpp:15169-15170`).

**One catch, from the window's own width rule.** The MTP window is
`S_mtp = min(--mtp-max-t, --spec, kMtpMaxT)` (`generate.cpp:11226`), so with our `--mtp-max-t 4` **both arms
above run four-row MTP windows and stop at depth 2** — they are then a run-to-run check on the same curve,
not two curves, and the wide window never appears in these counters. That is exactly what
`STRATA_SPEC_COST=1` does in production (the policy keeps the chain at what it measured best), so it is the
right *production* arm; it is the wrong *measurement* arm for depths 3..7, which is where a sparse tree's
siblings would go. So add one arm for the curve:

```sh
# arm C — the widest MTP window the drafter has (depth 7), for the p_i/h_i curve itself
STRATA_SPEC_COST=1 STRATA_SPEC_DEPTH=1 STRATA_MTP_TOP2=1 \
  strata-dsv41 <model pack args> --serve \
    --spec 8 --mtp-max-t 8 --kv-grow --aux-cpus auto \
  2> serve-c.log
```

`kMtpMaxT = 8` is the ceiling (`verify_kernels.hpp:26`), so depth 7 is the deepest this instrument can ever
see; the tool carries the last measured value deeper and says so in its notes. If the gate is nowhere near a
GO after arms A and B, arm C is optional: the verdict at depths 0..2 already decides it.

## 3. How to read the result

The counters land at the end of every request in the server log, one line per depth, and at the end of a
CLI run in the same form:

```
strata serve: spec depth 0: tested 1180 accepted 902 p=0.7644 rejected 278 runnerup 151 h=0.5432
strata serve: spec depth 1: tested 902 accepted 668 p=0.7406 rejected 234 runnerup 112 h=0.4786
strata serve: spec depth 2: tested 668 accepted 470 p=0.7036 rejected 198 runnerup 88 h=0.4444
...
```

(`tested` counts the windows that reached that depth; `rejected` only the ones where the depth was reached
*and* the draft was wrong, so `rejected ≤ tested`, and the two agree with `tested − accepted` except at a
depth the round did not draft, where there is no runner-up to ask and the rejection is not counted at all.)

Then:

```sh
python tools/tree_gate.py serve-a.log serve-b.log
```

It prints the `p_i`/`h_i` it used, the per-budget table (expected tokens and ms/token for the chain, the
dense top-2 tree and the best sparse tree, with the spine length and the sibling placement it chose), the
best shape of each family, the `h` a tree would need to tie the best chain, and the verdict. Useful knobs:

* `--expert-extra 0.30` — the §3 expert-union penalty on the tree's extra rows (raise it if
  `STRATA_ROUTE_STATS=1` shows a tree-like window's distinct experts running much above the chain's);
* `--s-table PATH` — a fresh `s(T)` from this run in `.tree-notes/frozen_rx6800xt.txt`'s format (medians per
  column), if the window cost has moved since those runs;
* `--p-lookup 0.90` — the lookup branch's first-token acceptance; the tool takes the run's own suffix rate
  when `--suffix-draft` was on, otherwise this default;
* `--max-branch-rows 4` — how long a fork arm may be; `1` restricts the search to leaves.

**How to judge the output**:

* `Gate 0: GO` means a tree is 10%+ ahead on tokens *and* cheaper per token than the best chain. Go to
  Stage 1 of `TREE_PLAN.md` §6 with that shape written down.
* `Gate 0: NO-GO` with the best tree within a few percent of the chain means the row price is the whole
  argument: stop, and spend the effort on the narrow-window chain instead (T = 2-4 for chat, which is what
  §5.2 already says).
* The `break-even h` line is the interesting number even under a NO-GO: it says how good a runner-up this
  draft head would have to have for a tree to pay. If it comes out above 0.9, no top-2 head will get there
  and the idea is dead on this card rather than on this draft head.
* If the measured `p_i` falls off quickly (0.8, 0.6, 0.4, …), look at the table's sparse rows before
  concluding: that is the one shape where a shallow spine plus siblings can beat the wide chain, and it is
  the case §5.4 predicts. If `p_i` is flat and high (0.9+), the spine is always the answer and the dense
  tree is hopeless.

## 4. What changed in the code, and what it costs

`src/core/mtp.cpp`:

* `record_top2(j)` is now called after each draft step's `h_prob_` read (`draft()`, the two places the step
  logits are read: the first step at `1712`, each later step at `1731`), so `top2_[j]` holds the runner-up
  of draft `j`'s head distribution.
* With `STRATA_MTP_TOP2=1` the round takes the step-at-a-time branch instead of the pipelined one: the
  runner-up is read from `head_logits_` row 0, and the pipelined branch overwrites that row with the next
  step before the host could read it. Same drafts, one launch at a time — **the flag is for rates, never
  for timing.** (`STRATA_SPEC_COST=1` already runs step at a time, so the two flags compose.)
* `top2_` is cleared at the head of every round, so a depth the round did not draft reads `-1`, and
  `record_top2` waits for the stream before its full-vocab `D2H` (the stream is non-blocking; the copy cost
  is one vocab read plus a scan per draft, tens of microseconds on the host, not on the GPU).

`src/program/generate.cpp`: the accept loop counts `t2_rej[a]`/`t2_hit[a]` at the first rejected depth `a`
(serve: `15171-15175`, CLI: `16782-16790`), skipping depths with no recorded runner-up, and prints one line
per depth for `STRATA_SPEC_DEPTH` and/or `STRATA_MTP_TOP2` at the end of every request (serve:
`15753-15759`, CLI: `16860-16867`). With neither variable set nothing is printed and nothing runs: the
production path is byte-identical.

Not covered: the Metal path (`strata::metal_engine::mtp_draft`) returns before any of this, and the `sycl/`
port keeps its own copy of `src/core/mtp.cpp` and `src/program/generate.cpp`, which were not changed here —
its counters stay empty until someone mirrors the same three lines. This arm is for the CUDA/HIP build.
