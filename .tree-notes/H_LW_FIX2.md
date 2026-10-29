# H-LW fix 2 — the MTP draft layer with a verify window wider than its graphs

Second fix on top of H-LW (windows 9..12). Nothing was built or run here: the build and every number below is for the
orchestrator. `V` = checked in the code, `P` = plausible, not verified on hardware.

## Root cause (V)

`--serve --spec 12 --mtp-max-t 4 --mtp mtp-local/rt` (suffix lookup on by default): the verify window is 9..12 rows,
the MTP was loaded with `max_t_ = min(o.spec, kMtpMaxT) = 8` (generate.cpp:5491) and its round/step graphs are
captured for 1..`max_t_` rows only (`capture_round`, `prepare_chain`). The draft round's catch-up — `record_front`
over the window's T rows, which writes their K/V — never held more than `max_t_` rows, so the first round *after* a
wide window failed at the entry check `T < 1 || T > max_t_ || ...` (src/core/mtp.cpp:1571, the block is 1571-1574
with this fix):
`mtp: draft arguments out of range` → the engine prints `ERR`, the server answers `400 invalid request`.

Nothing clamped it away:
* the check ran **before** the catch-up-off clamp `if (!mtp_catchup_all()) T = a + 1` (line 1578). With `a >= 8`
  accepted rows the default path computed `T = a + 1 = 9..12` on its own — no env var needed;
* `draft_first(o.spec, ...)` (generate.cpp:16496) hands the round `T = o.spec = 12` directly on the first round;
* the same entry exists in `chain_launch` (--pipeline-windows 2, generate.cpp:14835/14864 with `A.T` up to 12).

## What changed

`include/strata/core/mtp.hpp`, `src/core/mtp.cpp`:

1. **`draft()` / `chain_launch()`**: the bound on `T` is now `kVerifyMaxT` (12) instead of `max_t_`; then, if
   `T > max_t_`, the new `catch_up_wide()` runs first and `tokens`, `p`, `a`, `T` move to the round's rows
   (`tokens += w; p += w; a -= w; T -= w;`). Everything below that point is the old code with `T == max_t_`: the round
   graph `round_exec_[T]`, the staged cells, `h_row_[0] = a`, `max_steps`, the step graphs, `n_drafts` — unchanged.
2. **`catch_up_wide()`** (new): `k = T - max_t_` rows do not fit the round. The round's rows are contiguous and must
   hold the accepted row `a`, so the round starts at `w = min(a, k)`:
   * `a >= k` (the normal wide window: many rows accepted): the round keeps the window's **last** `max_t_` rows
     `[k, T)` and rows `[0, k)` are caught up first — one `prefill()` call.
   * `a < k` (a wide window that accepted little; only reachable with `STRATA_MTP_CATCHUP_ALL=1`, or `draft_first`
     on the first round, `a = 0`): the round keeps the rows `[a, a + max_t_)`, so `a` is its row 0, and rows
     `[0, a)` and `[a + max_t_, T)` are caught up first — two `prefill()` calls (the first empty when `a = 0`).
   Every call comes from the same buffer the round reads (`src_R_`, else `window_R_`), with the same tokens, at
   `cell0 = p + the row's offset`.
3. **`stage_source_R(T, row0)`**: the offset. Rows `[row0, row0+T)` of `set_source_R`'s buffer are copied to the
   front of the bound buffer (the round's graph copies `window_R_[0..T)` into `Rin_`, it cannot take an offset). When
   the rows are already in the bound buffer (`src_R_ == nullptr` or `== window_R_` — the serial serve/generate path,
   where `window_R_` is `ver.final_R_all()`) they are moved down **in place**, in chunks whose source starts where the
   previous chunk's destination ended, so no copy overlaps another.
4. `draft_first()` needed no change: it stages the window's rows then calls `draft()`.
5. Metal left alone: `o.spec` is capped at `kMtpMaxT` there (generate.cpp:3216), so a wide window cannot arise.

`src/program/generate.cpp` — three arrays a window > 8 also reached (see the list below): `ver.set_spec_q(...)` and
`policy.observe_probs(...)` are now given `min(T_mtp - 1, mtp.max_t() - 1)`, the number of drafts the MTP actually
made. Without it, `T_mtp - 1 = 9..11` read past the drafter's q list (mapped, `max_t_` rows) and past
`std::array<float, 8> dwin_s`, and judged the lookup rows against stale q.

## Why it is exact (V)

`prefill()` **is** the round's catch-up part: `capture_prefill` / `capture_prefill_dev` record
`record_forward(T, /*step_row0=*/-1)` = `record_front(T, row 0)` and nothing else, and the round's catch-up is
`record_front(T, 0)` (mtp.cpp:1300). The row's inputs are the same in both:
`step = {cell, cell+1, (cell+1)/4, cell+1}`, `pos = cell`, `Rin_` row = the window's final residual. `draft()`'s
`put(t, p + t)` writes exactly those four values and that position for cell `p + t`; `prefill()` writes them for
`cell0 + i`. So each row goes through the same kernels with the same data, whichever of the two passes carries it:
the K/V cells `p .. p+T-1` are identical to what a round that held all T rows would leave.

* The two passes cover **disjoint** cells whose union is the window (`[0,k) ∪ [k,T)`, or `[0,a) ∪ [a,a+max_t_) ∪
  [a+max_t_,T)`); K/V appends are per-cell scatters, so the order of the passes does not matter. The round's own
  attention ("rest") for row `a` runs after them, and the draft chain's cells `p + a + j` are the same (`p + a` is
  invariant under the shift), so the draft chain sees the same K/V.
* The offset only moves *where* the source rows sit, never their values.
* `T <= max_t_` returns from `catch_up_wide()` before any work and `stage_source_R(T, 0)` keeps its old early return:
  the production path (`--spec 4`, `max_t_ = 8` windows, all `--mtp-max-t <= 8` windows) is byte-identical, and
  `draft_first` with `T = 1` (the clamp with catch-up off) does nothing new.
* Per-row arithmetic is assumed independent of the width of the kernel call (multi-column MMVQ, the T-token GDN/GSA
  kernels, the batched K/V append, `fused_gr_read_multi`) — this is the invariant verify.hpp states for the window,
  the drafter's front is per-row by construction.

Two dependencies, stated rather than measured:
* `k = 1` (a window of exactly `max_t_ + 1` rows) makes the prefill take `record_front`'s fused norm+rope branch
  (`if (T == 1 && fuse_nr)`, mtp.cpp:948) where a wide round would take the norm/rope pair. The file already relies
  on those being bit-identical ("rope_parity check 6"); on HIP `fuse_nr` is false, so the pair runs either way. (P)
* In the in-place branch of `stage_source_R` the rows below `row0` in the bound buffer are overwritten. They are the
  residuals the prompt pass has just read; the round was their only remaining reader (the next window's `run()`
  rewrites `R_`, and `commit()` has already run). The one later reader of the whole buffer is the
  `STRATA_STATE_HASH` dump at the end of a run, which hashes the same bytes on both sides of a comparison. (V)

## Other things a window > 8 reaches in the serve path (each checked)

| what | state |
|---|---|
| verify window itself (`verify.hpp` / `verify.cpp`): `exec_`, `exec_nr_`, `launched_*`, `b_out_`, `last_tokens_`, `last_pos_b_`, `brow_`, `d_spec_`, `nf_*`, `groups_`, `prof_t_*` | sized `kVerifyMaxT` = 12 — H-LW, OK |
| `ver.set_spec_q(mtp.spec_q(), T_mtp - 1)` (generate.cpp:15144 serve, 16692 generate) | `T_mtp-1` up to 11 vs the drafter's q list (`h_q_`, mapped, `max_t_` = 8 rows, `draft()` writes at most 7). Host OOB read + stale q. **Fixed**: capped at `mtp.max_t() - 1` |
| `policy.observe_probs(dwin_s.data(), T_mtp - 1, a)` (serve, `STRATA_SPEC_COST=1`) with `std::array<float, 8> dwin_s` | OOB read at `T_mtp-1` = 9..11. **Fixed** (same cap); the generate path's `dwin` (a vector) had the stale entries, capped the same way |
| `t2_rej[8]`, `t2_hit[8]`, `dp_tested[8]`, `dp_ok[8]` (serve) | guarded by `a < 8` / `d < 8` — OK, untouched |
| `drafts`/`dprob` (`DS = max(S, mtp.max_t())`), `window`/`outv` (`WS = max(S, merge_T)`), `sbuf`/`cbuf` (`S`), `dwin` (`o.spec`), `window_hist` (`o.spec + 1`), `ctail` | sized by the window — OK |
| penalty-history rows: `hist_stage`, `d_hist` (`kPenaltyWindowCap * kVerifyMaxT`), `penalty_rows` (plain loop to T) | OK |
| `DraftPolicy`: `kMaxT = kVerifyMaxT`, `cost_`/`mtp_tok_`/`last_` are `kMaxT + 1`, `choose()` clamps the MTP start to `kMtpMaxT` and `kmax` to `max_t_ - 1`, `observe()`/`observe_chain()` clamp `t` | OK (H-LW) |
| `verify.cpp` diagnostics: `STRATA_ROUTE_STATS` (`rs_dev_` 9 buckets, `rs_win_[9]`) | guarded by `T <= 8`; wider windows are skipped — OK |
| pipeline windows (`--pipeline-windows 2`): `PW::tok`/`prob` are `kVerifyMaxT`; `chain_launch(A.T, ...)` | `chain_launch` now takes T > `max_t_` (same catch-up) — **fixed** |
| batch / slot paths (`--batch-mtp`, `slot_mtp`) | only `draft_first(1, ...)` — T = 1, untouched |
| the drafter's own buffers: `h_step_`/`h_pos_` (2·`max_t_` rows), `round_exec_[1..max_t_]`, `chain_tok_`/`chain_prob_[8]`, `h_out_`/`h_prob_` | only ever indexed with ≤ `max_t_` rows after the shift — OK |
| Metal (`metal/src/engine/window.cpp`) | `o.spec` capped at `kMtpMaxT`, the branch keeps its `max_t_` check — untouched |
| `sycl/` copies of `mtp.cpp`/`generate.cpp` | not touched (they are the pre-H-LW snapshot this branch already leaves behind). If the SYCL build compiles them, they need the same edit |

## What the orchestrator should test

1. **The report itself**: serve, `--spec 12 --mtp-max-t 4 --mtp mtp-local/rt`, a prompt with a long repeat (so the
   lookup fires), greedy. No `400 invalid request: mtp: draft arguments out of range`, the request runs to its
   `--max-new`. Repeat with `--mtp-max-t 8` (S_mtp = 8: the round holds 8 rows, k = 4 when `a = 11`).
2. **The `a < k` branch** (`w = a`, the round starting at row `a`): `STRATA_MTP_CATCHUP_ALL=1` with `--spec 12`, and
   the very first round of a `--spec 12 --mtp` session (`draft_first` hands it T = 12, a = 0 — the branch's extreme,
   a single catch-up of `[max_t_, T)`).
3. **No token changes**: the same greedy prompts (a) with `--mtp` off / `--spec 4` and (b) with `--spec 12`: every
   emitted token must be identical — the wide path must not move the output. Also with `--lookup-chain`, and with a
   second request continuing the same conversation (the drafter's K/V is reused across requests).
4. **The drafts are still good**: acceptance per window at `--spec 12` must be in the range `--spec 8` gives (a
   missing or wrong catch-up cell shows as a collapse in acceptance and as the same draft repeated). Compare
   `draft_accepted/draft_offered` and the per-depth counters over a few hundred windows.
5. **`--pipeline-windows 2`** with `--spec 12`: `chain_launch` gets `A.T` up to 12; check for the same error and for
   `STRATA_STATE_HASH` equality against the serial loop.
6. **`STRATA_SPEC_PROB=1`** (capped q list) and **`STRATA_SPEC_COST=1`** (capped calibration) with `--spec 12`, both
   sampling and greedy: no crash, `spec_windows` counting, `chain_rows` sane.
7. **HIP**: the same tests with `STRATA_MTP_PREFILL_SYNC` at its HIP default (the per-group prompt loop, i.e. the
   other prefill variant), and `=0` for the device-record one.
8. **Cost**: a wide round now costs one extra prompt-pass pass over `k = T - max_t_` rows (≤ 4 with `max_t_ = 8`, one
   small graph) before the round — the same front the round runs, so about `k / max_t_` of the round's own catch-up.
   Measure `ms/window` at T = 12 (STRATA_DECODE_TIMING, dt_draft) against the previous build on the R9700: it should
   be a fraction of the verify round, not a second round. (The alternative — prefill *all* T rows and let the round
   redo its own — was rejected for that reason.)
9. **First-use capture**: the catch-up goes through `prefill()`, which captures a small graph per chunk width (1..
   `max_t_` rows) on first use. `prepare_prefill()` captures 1..`max_t_` at the pipeline setup (that path gets the
   graphs for free); a plain serve session has whatever widths its prompt read captured, so the first wide round may
   capture one or two more — a one-time cost, not a per-round one. Worth watching in the timing log once (a stray
   sync in `dt_draft` on the very first wide window is that, not the fix).
10. Not tested here: nothing. No build, no GPU, no run.
