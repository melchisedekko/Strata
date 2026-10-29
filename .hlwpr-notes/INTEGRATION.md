# feat/hlw-pr4040: H-LW / P-T12 (feat/hlw-window12) + upstream PR #4040

Merge of `--lookup-max-t N` (PR #4040, windows up to 16 as two token groups) onto our production
branch (native 12-row verify kernels, `catch_up_wide`, MTP kept at 8). This file records what came
from which side, the flag semantics we settled on, the risks, and the commands to run.

Status: every conflicted hunk is resolved on disk and no conflict marker is left in the tree
(`grep -rn '^<<<<<<<\|^>>>>>>>\|^|||||||' .` is empty). Nothing was built, run, committed or
pushed: this session had no shell, so the whole merge is checked by reading the code only.
`git add` still has to be run (command at the end).

---

## 1. The one decision everything else follows from

`include/strata/kernels/verify_kernels.hpp`:

| constant       | H-LW / production | PR #4040 | merged |
| -------------- | ----------------- | -------- | ------ |
| `kVerifyMaxT`  | 12                | 8        | **12** |
| `kMtpMaxT`     | 8                 | (removed) | **8** |
| `kVerifyLongT` | (absent)          | `2 * kVerifyMaxT` = 16 | **16** |

`kVerifyMaxT` is the widest window a *token group* holds: the native kernels, the CPU expert pool
(`cpu::MAXT` is 12 as well) and the drafter all keep that width. `kVerifyLongT` is the widest
*window*: with the PR's split (`record_window`: `tb_/te_` at `(T + 1) / 2`) a window past 12 runs as
two groups of at most 8 rows, so 16 rows are 8 + 8, 13 rows are 7 + 6. That keeps the PR's layout
("two groups of native rows" - 8 is a native row count) without a second kernel path, and it is
the `--spec-split` layout production already has.

`kVerifyLongT` is hard-coded to 16 rather than `2 * kVerifyMaxT`: with the merged 12 the latter
would read 24 and quietly make a 24-row window legal (`--lookup-max-t` is clamped to
`kVerifyLongT`).

---

## 2. Conflict by conflict

### include/strata/kernels/verify_kernels.hpp (1)
Constants block. Kept H-LW's 12 / 8 (production kernels and drafter graphs are built for them),
took the PR's `kVerifyLongT` concept at 16, rewrote the comment to say what a group is and how the
split works. The PR's own comment ("two groups of at most kVerifyMaxT each") is wrong once
`kVerifyMaxT` is 12, so it was replaced.

### include/strata/core/verify.hpp (5)
All five are array sizes indexed by the window size T, which can now be 16:

| member | side taken | why |
| --- | --- | --- |
| `#include` comment | H-LW wording, both capacities named | cosmetic |
| `prof_t_sum_`, `prof_t_win_` | PR (`kVerifyLongT + 1`) | indexed by T up to 16 |
| `last_tokens_` | PR (`kVerifyLongT`) | holds T tokens |
| `exec_`, `exec_nr_`, `launched_`, `launched_nr_` | PR (`kVerifyLongT + 1`) | one graph per window size |
| `groups_` | PR (`kVerifyLongT + 1`) | per window size: its group count (1 or 2) |

### include/strata/spec/draft_policy.hpp (1)
Took H-LW's two constants (it has the `kMtpMaxT` member the rest of `choose()`/`keep_draft()` uses,
which the PR had dropped) and set `kMaxT = strata::kernels::kVerifyLongT` (16) instead of H-LW's
`kVerifyMaxT`, which is what the PR's `kMaxT = 16` was for: the cost/acceptance tables must be
able to price 13..16.

### src/spec/draft_policy.cpp (2)
* **`kShape`** (the prior cost curve for widths not measured yet): H-LW's table kept verbatim for
  T1..T12 - it is the RX 6800 XT measurement spliced into the RTX 5070 shape so the curve stays
  continuous at T8. The PR's table (`4.0, 4.4, ..., 6.8` from T9) was dropped: it is its own
  extrapolation and is discontinuous with our measured T12 (4.53 vs 5.2), which would overprice a
  13-row window and keep the policy from ever measuring it. T13..T16 were added by continuing the
  curve's own local slope (T10 199.6 -> T12 223.3 ms is about 12 ms a row, 0.24 in shape units):
  `4.77, 5.01, 5.25, 5.49`. The comment says exactly that.
* **`t_full`** (the full window a proposal would make, used for the stale re-probe and the
  unmeasured-size probe): merged as `fit(kmax + 1)`. That is H-LW's `kmax` - which caps the window
  at the match length or `kMtpMaxT`, whichever is larger - plus the PR's `fit()`, so a size whose
  graph found no VRAM is never re-probed. The PR's `fit(std::min(lookup_k, max_t_ - 1) + 1)` was
  rejected: it ignores the match cap, and through the probe clause it lets a *short* match open a
  window past `kMtpMaxT` (H-LW's test pins that: "a short match keeps the window within the MTP's
  cap"). Verified against both test sets by tracing the numbers.

### src/spec/draft_policy_test.cpp (1)
Both blocks kept, each in its own scope (both declare `p`): H-LW's `--spec 9..12` cases and the
PR's sizes/disable/`fit()`/chain cases. Added two cases in H-LW's style for the new widths
("a long match fills a 16-row lookup window (--lookup-max-t)", "a short match stays within the
MTP's cap past 12"). Expected output of the merged file is `PASS`.

### src/core/mtp.cpp (1)
H-LW's `catch_up_wide` and its `stage_source_R(T, row0, err)` kept verbatim - that is production's
K/V catch-up, including the in-place row shift for the rows already in the bound buffer. The PR's
`draft_long()` entry point is kept (both call sites in `generate.cpp` use it) but its body is now a
forward to `draft()`: the PR's version prefills rows `0..a-1` and then runs row `a` as a one-row
round, a second catch-up path for what `catch_up_wide` + the row shift already do, and one that
would have needed a second buffer layout. `draft()`'s own bound was raised from `kVerifyMaxT` to
`kVerifyLongT`, which is the only thing a 13..16-row window needed there; the round itself still
runs on `max_t_` rows.

### src/program/generate.cpp (2)
* **Usage text**: both sides merged - H-LW's `--spec` paragraph (12-row lookup windows, the MTP's
  windows staying at 8) plus the PR's `--lookup-max-t` / `--lookup-sizes` lines. The PR's
  `--lookup-max-t` line said "the MTP keeps --spec"; it now says "the MTP keeps --spec or
  --mtp-max-t", which is the semantics we chose (section 3). `--lookup-sizes`' default now reads
  "MTP+1, MTP+2, 12 and N" (section 3 again).
* **The MTP drafter's window width** (`mtp_t` passed to `mtp.load`): H-LW's `kMtpMaxT`, i.e. 8 rows.
  The PR widened the drafter's graphs to `kVerifyMaxT` (8 for it, 12 for us) because in its world
  `--spec` *is* the MTP window; with `--mtp-max-t 6 --lookup-max-t 16` the drafter is asked for 6
  rows and a wider window is caught up in parts, so widening its graphs would only cost VRAM.
  The comment says so.

---

## 3. Changes outside the conflicted files (all for the above to hold)

`src/core/verify.cpp`
* `profile_by_t_report()` and `accumulate_profile()`: the per-T profiler bound went from
  `kVerifyMaxT` to `kVerifyLongT`, so a 13..16-row window is attributed instead of dropped
  (`STRATA_VERIFY_PROFILE` only; nothing at T <= 12 changes).
* `note_nonfinite()`: the per-row non-finite scan went to `kVerifyLongT` too; otherwise rows 12..15
  of a 16-row window would not be checked (the flag buffer `h_nf_` is already `kVerifyLongT` rows,
  the PR side).
* The one-stage check's message no longer hardcodes "8 tokens"; it prints `kVerifyMaxT`.
* The `init` comment on the CPU cap rewritten: `min(max_t, kVerifyMaxT) > cpu::MAXT` is a no-op in
  this build (`cpu::MAXT` is 12 = `kVerifyMaxT`) but it is the right guard if either moves.

`src/program/generate.cpp`
* `lookup_size_mask()` default sizes now include `kVerifyMaxT` (12) as well: `{MTP+1, MTP+2, 12, N}`.
  Without it, `--spec 12 --mtp-max-t 6 --lookup-max-t 16` would lose the 12-row window that
  production measured best, which would be a silent regression for anyone adopting the new flag.

`include/strata/core/mtp.hpp`
* `draft_long()`'s doc comment now describes what it does (a forward to `draft()`), not the PR's
  one-row-round implementation.

`docs/DETAILS.md`
* New paragraphs under "Draft layer": what `--lookup-max-t 16` does, `--lookup-sizes`, the two
  token groups, how a width is priced before it is measured, that a width whose graph does not fit
  is dropped, and that `--spec` / `--mtp-max-t` keep their meaning.

---

## 4. Flag semantics (the production command line)

With no new flag the tree behaves as 4cfe19b0: `--spec` up to 12, every lookup size allowed,
`--mtp-max-t 0` means `--spec`.

`--lookup-max-t N` (engine flag, `--serve` or the CLI loop; needs `--suffix-draft > 0` and
`--spec >= 2`):

1. `o.spec = max(o.spec, min(N, 16))` - the verify window's ceiling, i.e. `Verifier::max_t` and the
   arena are sized for N.
2. If `--mtp-max-t` was **not** given, it is set to `--spec` as it stood, so the MTP keeps the
   windows it had. An explicit `--mtp-max-t M` is never rewritten - this is the PR's rule
   ("`--spec S --lookup-max-t N` sets `mtp_max_t = S`") with the guard that makes it harmless for
   us. The MTP's effective width stays `S_mtp = min(min(mtp_max_t, S), kMtpMaxT)`.
3. The sizes a lookup or chained window may take (default, unless `--lookup-sizes A,B,...`):
   every size up to `S_mtp`, then `S_mtp + 1`, `S_mtp + 2`, `kVerifyMaxT` (12) and `N`.

So:

| command | verify ceiling | MTP windows | lookup sizes |
| --- | --- | --- | --- |
| `--spec 12 --mtp-max-t 6` (production) | 12 | 6 | 1..12 (all) |
| `--spec 12 --mtp-max-t 6 --lookup-max-t 16` | 16 | **6** (unchanged) | 1..6, 7, 8, 12, 16 |
| `--spec 12 --lookup-max-t 16` | 16 | 8 (its graphs' width) | 1..8, 9, 10, 12, 16 |
| `--spec 6 --lookup-max-t 16 --lookup-sizes 7,8,10,12,16` (the PR's arm) | 16 | 6 | 7, 8, 10, 12, 16 |

Layer splits and `--pipeline-windows` stop at 12 rows (the hand-off buffers) with a line in the
log; `--batch` / `--batch-mtp` windows stop at 12 as well.

---

## 5. VRAM at 16 rows with `--kv-resident`

Audit of `src/core/verify.cpp` (read, not measured):

* **Per window (T, up to `max_t_ = 16`)**: everything is one `cudaMalloc` arena, printed at startup
  as `strata verify: window up to N tokens, X MiB of device buffers`. The row-proportional buffers
  are `R_`, `xn_` (T * hc * n_embd), `mixed_`, `bo_`, `head_mixed_`, `ple_`, `emb_`, `shared_`,
  `qfull_`/`qcur_`/`kcur_`/`vcur_`/`attn_`, `scores_` (T * max_blocks), `sel_` (T * cap_),
  `attn_scratch_` (T * attn_scratch_floats_), `qkv_L_`/`h_L_`/`gate_L_`/`beta_L_` per GDN layer,
  `logits_` (n_expert), `head_logits_` (n_vocab - the biggest per-row term), `hist_snap_`, plus the
  mapped staging `x_`, `ple_`, `ids_`, `w_`, `ymiss_` (T * k * n_embd floats of pinned host memory).
  Going 12 -> 16 rows adds 4 rows of each: +4/12 = **+33%** of that part. `--kv-resident` is not
  involved (it reserves KV cells in the session); the arena and the graphs come out of the VRAM
  that `--expert-cache auto` would otherwise take, which is why the expert-cache line in the log
  is the number to compare between the arms.
* **Per group (at most 8 rows for a window past 12)**: every buffer sized by `kVerifyMaxT`
  (`qcols` q8_1 columns, `d_spec_`, the `rows[]` tables, the GDN group kernels, the CPU expert
  scratch). Unchanged, and the split keeps a group at 8 rows or fewer for every T <= 16.
* **Graphs**: `exec_`/`exec_nr_` now hold 17 entries instead of 13; one captured graph per width
  actually used. The help text's 20-35 MiB a graph (the PR's figure) applies, and the default
  sizes `{7, 8, 12, 16}` on top of the MTP's 1..6 add at most 4 lookup graphs.
* **When it does not fit** it degrades instead of failing: `--serve` drops the width
  (`graph_fits()` -> `policy.disable(t)`, one log line, next smaller width runs), the CLI loop
  narrows `win_cap` by one row on an out-of-memory capture.
* `head_logits_` and the head are chunked by `kFusedGrMaxT` (12) columns, so a 16-row window's head
  runs 12 + 4 - already in the merged code, nothing to change.

---

## 6. Risks and what was not verified

1. **Nothing was compiled or run.** No shell in this session; the merge is checked by reading.
   The first thing to look at is a build of the HIP target with `STRATA_BUILD_TESTS=ON`.
2. **`catch_up_wide` edge case (pre-existing on H-LW, not introduced here).** In `draft()` and
   `chain_launch()`, `w = min(a, T - max_t_)` and then `T -= w`. With
   `STRATA_MTP_CATCHUP_ALL=1` (off by default) and `a < T - max_t_`, the round is left with
   `T - a > max_t_` rows while its graphs and `h_tok_`/`h_step_`/`h_pos_` hold `max_t_`. The default
   path sets `T = a + 1` first, so `w == k` and the round is exactly `max_t_` rows. Suggested
   follow-up (not done here, it is production code I could not test): `T = std::min(T - w, max_t_)`
   in both places.
3. **`STRATA_SPEC_PROB` / `set_spec_q`** only stages the drafts' q lists for windows up to
   `kVerifyMaxT`; a 13..16-row lookup window runs as before (its rows past the MTP's are point
   masses). No probabilistic acceptance on those rows.
4. **`STRATA_COMMIT_BATCH=0`** (and the Metal engine) cannot commit a window past 12:
   `capture_commit()` refuses with an explicit message. The batched commit is on by default and
   takes up to `kVerifyLongT` rows.
5. **`--lookup-max-t` is an engine flag.** `strata launch` (strata_control) does not forward it and
   `strata_control/tune_knobs.py` does not know it, so the A/B below runs the engine
   (`strata generate --serve`) with the launcher's own model flags, as the measurement did.
6. **The T13..T16 prior in `kShape` is unmeasured** - an extrapolation of the T10..T12 slope, used
   only until that width has three samples (`kProbes`) and with the first capture discounted
   (`clamp_sample`). A width that looks expensive on its first rounds still gets re-tried.
7. `sycl/` and `metal/` are HEAD-only trees and were not touched; they keep their own
   `kVerifyMaxT` (12 and 8) and 12-row ceilings.
8. The split at `(T + 1) / 2` is not what the PR tested for `--lookup-max-t 16` under a *different*
   `kVerifyMaxT`, but it is the same code path the PR wrote and it only ever produces group sizes
   the kernels already handle (<= 8).

---

## 7. Commands

### Build and unit tests (orchestrator, GPU box)

```sh
# HIP build with tests, in a build dir of your choice
cmake -S . -B build-hlwpr -DSTRATA_ENABLE_HIP=ON -DSTRATA_BUILD_TESTS=ON
cmake --build build-hlwpr -j"$(nproc)"

# the policy (both test sets, merged) and the kernel parities the merge touches
ctest --test-dir build-hlwpr -R 'draft_policy_test|suffix_drafter_test|controller_test|gdn_parity|kv_window_parity|batch_rows_parity|verify_batch_parity|resident_plan_parity' --output-on-failure

# Terminal and Control tests (no GPU, per AGENTS.md)
python -m pytest tests/terminal
```

`draft_policy_test` must print `PASS`; `gdn_parity --selftest` covers every T from 1 to
`kVerifyMaxT` (now 12) of the per-group GDN kernels, which is where the two token groups land.

### A/B arms (`--serve`, RX 6800 XT, 89 prompts)

Environment for all arms: `STRATA_SPEC_COST=1`. Common engine args as in the production run
(`--expert-cache auto`, `--aux-cpus auto`, `--kv-resident 65536`, `--max-context ...`, the native
pack flags the launcher writes). Add `--prompt-cache 0 --adapt-swaps 0 --pcie-frac 0` for the
byte-identical repeats (docs/DETAILS.md, "Reproducible output").

* **A - production (base):** `--spec 12 --mtp-max-t 6`
* **B - merged, the recommended line:** `--spec 12 --mtp-max-t 6 --lookup-max-t 16`
  (default sizes 1..6, 7, 8, 12, 16)
* **B2 - same, sizes spelled out** (identical to B, for a reproducible command line):
  `--spec 12 --mtp-max-t 6 --lookup-max-t 16 --lookup-sizes 7,8,12,16`
* **C - the PR's arm, for the reference gain:** `--spec 6 --lookup-max-t 16 --lookup-sizes 7,8,10,12,16`
* **D - isolate 13..16:** `--spec 12 --mtp-max-t 6 --lookup-max-t 16 --lookup-sizes 8,12,16`
  (A vs B vs D says whether the wide windows pay; B vs C says whether our 12-row base is what the
  PR lacks in chat)

For every arm, collect from the log: `strata verify: window up to N tokens, X MiB of device
buffers`, the expert-cache line, and the `STRATA_SPEC_COST` table (`T1:...T16:...`) after the run.
Losslessness: greedy, one prompt per request, the output token ids must be byte-identical across
A, B, C, D for the same prompt and the same `--spec-min-p` - the window width only chooses which
drafts are offered.

### Gate before `git add`

```sh
grep -rn '^<<<<<<<\|^>>>>>>>\|^|||||||' --include='*.cpp' --include='*.hpp' --include='*.h' --include='*.md' .
git diff --check          # whitespace
git add include/strata/kernels/verify_kernels.hpp include/strata/core/verify.hpp \
        include/strata/core/mtp.hpp include/strata/spec/draft_policy.hpp \
        src/core/verify.cpp src/core/mtp.cpp src/spec/draft_policy.cpp \
        src/spec/draft_policy_test.cpp src/program/generate.cpp docs/DETAILS.md \
        .hlwpr-notes/INTEGRATION.md
```

Not done here: this session had no shell, so nothing was built, run or staged.
