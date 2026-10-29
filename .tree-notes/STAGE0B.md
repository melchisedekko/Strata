# STAGE0B — the per-round trace, and the gate that reads it

Status: the instrument and the tool are written and read against the code; **neither was built nor run for this
note**. Every number below that is not marked measured is arithmetic on the brief's figures or on
`.tree-notes/s_table_t12.txt`.

Stage 0 (`STAGE0.md`, `tools/tree_gate.py`) pooled every round into one acceptance curve per depth and priced a
tree from the means. The averages hide the case that matters: a runner-up row pays only in a round where the
top-1 draft is uncertain, and EAGLE-2 builds its tree from exactly that signal, per round. Stage 0b records the
rounds, and replays them one at a time under a confidence gate. It is still measurement only: no tree kernel,
no change to what the engine emits.

## 1. What changed

### 1.1 The drafter's runner-up probability (`include/strata/core/mtp.hpp`, `src/core/mtp.cpp`)

`record_top2` already scanned the step's head logits for the best and second-best token. It now also writes the
second-best token's **probability**, from the same pass:

* `row_top_prob` writes a row's probability as `1 / sum(exp(l - l_top))` (`src/kernels/cuda/verify_kernels.cu:664-680`),
  so the runner-up's probability is that same normaliser times `exp(l2 - l1)`. No second pass over the vocabulary.
* `record_top2(int j)` became `record_top2(int j, float p1)` (`mtp.cpp:533`); it stores the token as before and the
  probability in the new `top2_p_` (`mtp.hpp:235`), read by `top2_prob(j)` (`mtp.hpp:77`, -1 = not recorded).
  Both call sites (`mtp.cpp:1729`, `mtp.cpp:1748`) pass the draft's own probability, the value the window was
  chosen from - the same one `dwin_s`/`dprob` hold.
* `trace_env()` (`mtp.cpp:524`) is the new switch, and `want_top2 = top2_env() || trace_env()` (`mtp.cpp:1577`):
  a traced run records the runner-up without also asking for `STRATA_MTP_TOP2=1`. Recording the runner-up forces
  the step-at-a-time draft path (the pipelined one overwrites `head_logits_` row 0): **a traced run measures
  rates, never timings.**

### 1.2 The trace (`src/program/generate.cpp`)

`SpecTrace` (`generate.cpp:1104-1162`) writes one CSV line per verify round whose rows came from the MTP drafter:

```
request,p,T,a,ru_overlap,p1_0,p2_0,acc_0,ru_0,p1_1,p2_1,acc_1,ru_1,...
```

* `request` — a counter of the requests this process served; `p` — the window's first position; `T` — the
  window's rows; `a` — the drafts the model accepted (the round commits `a + 1` tokens).
* then four fields per drafted depth `j` (`j = 0` is the window's second row): the draft's own probability, its
  runner-up's probability, whether the depth was accepted (`1`, `0` at the first rejection, `-1` past it), and
  whether the runner-up was the model's token at the first rejected depth (`1/0`, `-1` elsewhere).
* `ru_overlap` is always `-1`; section 2 says why.

Hooks: the serve loop at `generate.cpp:15237-15238` (the serial `--serve` decode loop, not the
`--pipeline-windows` path) and the CLI loop at `generate.cpp:16852-16853`, both **at the accept site**, because
the next round's `draft()` replaces `dprob` and `top2_`. Flushed once per request: `generate.cpp:15823` (serve)
and `generate.cpp:16900` (CLI, one request per run). Rounds that are not MTP drafts are not logged: the first
window (prompt tokens), a suffix/lookup window, and a window with `T_mtp <= 1`.

The CLI's old `STRATA_SPEC_TRACE` format - `T a sfx ms p1 p2 ...`, from a `std::FILE*` the CLI opened with
`"w"` and wrote at the end of every round - is **replaced**. Nothing in the tree read it (a `grep
STRATA_SPEC_TRACE` found only its own two lines), and its numbers are all in the new line, and more.

### 1.3 The tool (`tools/tree_gate.py`)

`--trace FILE...` (docstring `tree_gate.py:36-73`, code `273-426`) reads the CSV and replays every round under
two policies, priced on the same measured `s(T)`:

* **chain as run** — the round as recorded: `a + 1` tokens for `s(T)` ms.
* **runner-up row** — if the *least confident* drafted depth of the round has `p1 < theta` (theta over
  0.20..0.90, step 0.05), one sibling row holding the drafter's runner-up is added there. It earns a token
  exactly when the first rejection is at that depth and the runner-up was the model's token; otherwise nothing
  (a sibling that leaves the spine is a leaf - `TREE_PLAN.md` §5.4). Two row budgets:
  * `same` — the window keeps `T` rows, so the chain's deepest row makes room. A round whose `T-1` drafts were
    all accepted then gives one token back.
  * `plus1` — `T + 1` rows, priced at `s(T + 1)`; a round already at the 12-row ceiling (`kVerifyMaxT`) stays a
    chain and is counted.
* the sibling is a different continuation from the chain's rows, so its row carries the expert-union penalty
  modelled in `TREE_PLAN.md` §3: `extra x (s(T') - s(1)) / (T' - 1)` for that one row (`--expert-extra`, 0.30).

It prints the trace's own rates (rounds, mean `T` and accepted drafts, the `h` at the first rejection by depth,
the mean `p2` there), the chain as run in tokens/round and ms/token, both policies for every theta, the best
theta, and **Gate 0b: GO** when the best policy's ms/token is at least 3% below the chain as run's. The old
per-depth-log mode is unchanged (`--margin` now defaults to 0.10 there, 0.03 with `--trace`).

## 2. The expert-overlap measure - skipped, and why

The task asked, when the trace is on, to log how many of the runner-up's would-be experts are already in the
window's union. It is **not** logged, and the `ru_overlap` column carries `-1`.

The runner-up's routing does not exist anywhere to read. The router's top-10 for a row is produced while that
row runs (`src/core/verify.cpp`; `STRATA_ROUTE_STATS` counts the union per layer and per row); a window holds
the token of the last accepted row and its own drafts, **never the runner-up token** - the runner-up is a
different token at the same depth, and the accept walk compares `window[a+1] == outv[a]` row by row
(`generate.cpp:15226`). So its expert set requires exactly one extra forward of that token, which is what this
stage forbids. The drafter's own MoE routing for the draft step is on the device and is a *different* model's
routing (a 512-expert layer of the draft head, `mtp.hpp:9-11`), so it would answer a different question. The
model instead keeps Stage 0's modelled penalty (`TREE_PLAN.md` §3: a tree's rows miss less overlap than a
chain's, +30% of the extra rows' cost, `tree_gate.py:163-165`). The cheap way to measure it, if a later stage
wants it, is to *add* the row: the next window's router output is then the measurement.

## 3. Why production is unchanged when unset

Every new path is behind a `getenv`, read once:

* `STRATA_SPEC_TRACE` unset: `SpecTrace` opens nothing (`f` stays null, `generate.cpp:1119-1123`), `round()`
  returns on its first line, `end_request()` too, no file is created, no line is written.
* `STRATA_SPEC_TRACE` and `STRATA_MTP_TOP2` unset: `trace_env()` and `top2_env()` are false, `want_top2` is
  false, so `draft()` takes the same pipelined-or-serial decision it took before, `record_top2` is never
  called, and `top2_p_` stays empty. The `top2_p_.assign` at `mtp.cpp:1579` only runs under `want_top2`.
* the trace's two call sites are a test on the round and a null check inside `round()`; nothing else on the
  default path changed. No default value, no flag, no output line moved.

Nothing here needs a parity test to be *seen* to be a no-op, but the usual one still applies: a greedy run of
this build against the last release must be token-identical and equal on `STRATA_STATE_HASH`.

## 4. The run

The production stack this stage is about: `--spec 12 --mtp-max-t 6` with `STRATA_SPEC_COST=1` (the MTP window
is capped at 6 rows, 5 drafts, and the cost rule keeps a narrower one when its expected tokens per ms say so -
the trace records the width each round actually used). Greedy only: temperature 0 / top-k 1, no penalties, no
`STRATA_SPEC_PROB`, no `--suffix-draft`, no `--lookup-chain` (their windows are skipped by the trace anyway,
and a sampled request's draft probability is the target's chain probability, not the draft head's).

```sh
rm -f .tree-notes/trace-prod.csv    # the writer appends; a fresh run wants a fresh file

STRATA_SPEC_TRACE=$PWD/.tree-notes/trace-prod.csv STRATA_SPEC_COST=1 STRATA_SPEC_DEPTH=1 \
  strata launch --family deepseek41 --model ist-das-2.00bpw --yes --no-tui \
    --spec 12 --mtp-max-t 6 --kv-grow --aux-cpus auto
```

Then the same greedy chat and code prompt sets Stage 0 used, enough requests that the file has a few hundred
rounds (one line per round; 500 lines is 500 rounds). `strata launch --status` names the run; the engine's
stderr holds the old per-depth counters as a cross-check.

Optional, when the first result is close to the gate: the same run with the narrow window (`--spec 4
--mtp-max-t 4`, where the cost rule keeps two- to four-row windows). What decides an add-a-row arm is the
row's price against the round it joins, and that is lower there: one row on a two-row round costs `s(3) -
s(2)` = 20.7 ms for the 1.83 tokens such a round commits, so a runner-up that always paid would take it from
39.9 to 34.5 ms/token (13.5% better, clear of the gate). The same row on a six-row round cannot - section 5.

Read it:

```sh
python tools/tree_gate.py --trace .tree-notes/trace-prod.csv
python tools/tree_gate.py --trace .tree-notes/trace-prod.csv --expert-extra 0.0   # the no-penalty bound
python tools/tree_gate.py --trace .tree-notes/trace-prod.csv --json > trace.json
```

**Do not read the traced run's own tok/s.** `STRATA_SPEC_TRACE` forces one draft step per graph launch and a
full-vocabulary copy plus scan per draft, so the wall clock is slower than production's on purpose. Every
number Gate 0b prints is priced from the measured `s(T)` table instead, the same table Stage 0 used.

## 5. How to read the result

The tool prints, in order:

```
trace: <n> rounds from <k> request(s); mean T .., mean accepted .. of T-1, mean draft p1 ..
       <m> rounds (..%) were rejected inside the drafts; the runner-up was the model's token in <hits> (h ..)
       at the first rejection: mean p1 .., mean runner-up p2 ..
       depth  rejected  ru right   h_j     p1        <- where the value is, by drafted depth
chain as run: <t> tokens/round, <ms> ms/token, <tok/s>
same row budget: theta added paid tok/round ms/token delta
+1 row:          theta added paid tok/round ms/token delta
best: ...   Gate 0b: GO / NO-GO
```

* `h` and the `h_j` column are Stage 0's `h_i`, now with a per-round `p1` beside them: `h_j` is the share of the
  rounds rejected at depth `j` where the runner-up was the model's token. A depth with a high `h_j` **and** a
  low `p1` is where a sibling row has value.
* `mean runner-up p2` is the number Stage 0 could not have: how much probability the second-best draft carries
  (a mean `p2` of 0.02 next to `p1` 0.85 says the head is confident even where it is wrong).
* `paid` counts the rounds where the added row earned a token; `added` the rounds it was placed in. `paid/added`
  is the realised `h`, and the `delta` column is what that was worth.
* **Gate 0b: GO** means the best `(theta, budget)` is 3%+ cheaper per token than the chain as run. Then the
  shape is worth its draft-walk kernel: go to Stage 1 with that theta and that placement written down.
  **NO-GO** means stop, as Stage 0 stopped - and the table still says whether the reason is the row price (the
  `delta` barely moves with theta) or the runner-up (it moves but never enough).

**What it takes to pass, worked out at a six-row window (the production cap).** `s(6) = 140.2` ms,
`s(7) = 165.8` ms and `s(1) = 66.9` ms are the medians of `.tree-notes/s_table_t12.txt` [measured, Stage 0].
With the brief's per-depth acceptance (0.83, 0.86, 0.88, 0.90, 0.92) a 6-row chain commits 4.26 tokens a
round: 32.9 ms/token.

* **+1 row**: 165.8 + 0.30 x (165.8 - 66.9)/6 = 170.7 ms. A GO needs 4.26 x 1.258 = 5.35 tokens, i.e. one row
  must add 1.09 - more than the single token it can ever add. **This arm cannot pass at T = 6 whatever the
  runner-up does**; the trace can only confirm it, or show that the 6-row window was the wrong width to test.
* **same budget**: 140.2 + 0.30 x (140.2 - 66.9)/5 = 144.6 ms, so a GO needs 4.53 tokens a round. The swap gives
  up a token in every round the chain was accepted whole (0.52 of them at that acceptance) and earns one when
  the sibling's depth is the first rejection. With the brief's `h = 0.45` and the sibling placed at the least
  confident depth (rejected 0.17 of the time at `p1 = 0.83`) it earns 0.08 and lands at 3.8 tokens: 38 ms/token,
  15% worse. To reach 4.53 the row must pay in about 0.8 of **all** rounds - a runner-up that is right whenever
  the top-1 is wrong *and* a window that is rejected at the least confident depth four times in five.

The one thing that would overturn this, and the reason to run it: if the rounds split into confident ones (the
gate never fires) and a minority of genuinely uncertain ones (it fires, the rejection is at the least confident
depth, and the runner-up takes it), the firing rate times the per-firing payoff can exceed the 0.27 tokens a
round that the swap needs. Only the trace says whether such rounds exist, and the `h_j`/`p1` table says at
which depth.

Two other readings worth writing down in the result:

* if `mean runner-up p2` is `-1`, the runner-up was not recorded: the run used a build without §1.1, or the
  Metal path (`strata::metal_engine::mtp_draft` returns before any of this);
* if every row of the trace has the same `T`, `STRATA_SPEC_COST` kept one window width the whole run - the
  replay is then a single width, and the narrow-window arm is the one to compare it with.

## 6. Limits

* The `--pipeline-windows` decode path is not instrumented. It has no per-depth counters either
  (`generate.cpp:15229-15230` is the serial loop's), so Stage 0's numbers and these are the serial path's.
* The Metal path and the `sycl/` port keep their own copies of `mtp.cpp`/`generate.cpp` and are untouched, as in
  Stage 0. This is the CUDA/HIP arm.
* `T = 1` rounds and lookup/suffix windows are not in the trace, so the baseline is the drafted rounds only;
  both arms are priced over the same rounds, so the comparison holds.
* The tool prices a round as `s(T)` and ignores the draft walk and the commit, in both arms. It compares row
  budgets, it does not predict tok/s; and the sibling row's own drafting cost (one MTP step) is not in it -
  the `same` arm pays for the row it swaps in but not for walking it.
* `s(T)` is the same curve Stage 0 used: T1..T8 from three runs on this card, T9..T12 from
  `src/spec/draft_policy.cpp:13-18`. A fresh `--s-table` from this run is the honest thing to pass if the
  window cost has moved.
* No `docs/` page was touched: `STRATA_SPEC_TRACE` is documented in the code (`generate.cpp:1104-1117`), here,
  and in `tools/tree_gate.py`'s docstring.
