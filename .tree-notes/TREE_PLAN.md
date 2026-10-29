# TREE_PLAN — tree verification for the H-LW verify window, and whether it can pay on the RX 6800 XT

Status: design only. Nothing was built, run or profiled for this note. Every number is either
(a) measured and recorded in `.tree-notes/frozen_rx6800xt.txt` / `src/spec/draft_policy.cpp:13-18`,
(b) given in the brief for this task, or (c) arithmetic on those. Code claims carry `file:line`;
`[V]` = checked in the code or docs of this tree, `[P]` = plausible, not verified on hardware.

**Verdict in one paragraph.** The recurrent half of the model (36 GDN layers) is *not* the obstacle:
the existing verify/commit split already keeps the 117.7 MB of recurrent state out of the window, and a
tree can be walked per-row in the same registers at the same per-row cost, exactly. The full-attention
half (12 QSA layers) is the real obstacle, for one structural reason: the indexer pools its keys in
groups of four *positions* (`native_qsa_indexer.cu:60-117`), so two rows at the same depth collide in the
pooled table and the selection stops being the linear one. That is fixable at contexts under 2,051 cells
(`qsa.hpp:127-136`, identity selection) and costs a per-branch pooled table beyond it. But the arithmetic
says it does not pay here: with rows at 12-14 ms each and per-draft acceptance 0.68 (chat) / 0.93 (code),
**no 12-row window of any shape — chain or tree — beats the 4-row chain this machine already runs for
chat**, and for code the 10-12-row *chain* is already the optimum while a tree's ceiling at 12 rows is
2.2x worse. A top-2 tree of T rows can only ever reach depth ⌊log₂(T+1)⌋; the chain at the same row
budget reaches depth T−1. Stage 0 (one afternoon, ten lines in a diagnostic path, no kernels) is designed
to confirm or kill that before anything else is written.

---

## 1. How verification works today

### 1.1 One window = one captured graph over T rows

`Verifier::run(T, tokens, pos0, …)` (`include/strata/core/verify.hpp:104-106`) runs the last accepted
token plus T−1 drafts through **all 48 layers in one graph** (`verify.hpp:3-4`) and returns `out[t]` = the
head's argmax after row t. T is 1..`kVerifyMaxT` = 12 (`include/strata/kernels/verify_kernels.hpp:23`);
the MTP's own windows stop at `kMtpMaxT` = 8 (`verify_kernels.hpp:26`).

Row-local working buffers are allocated once for the whole window, one slot per row:
`qkv_L_`, `h_L_`, `gate_L_`, `beta_L_`, `z_`, `y_`, `qfull_`, `qcur_`, `kcur_`, `vcur_`, `idx_raw_L_`
(`src/core/verify.cpp:874-879`). That matters for a tree: **row index = node index, and the buffers
already hold a row per node**, so a tree needs no new row storage in the GDN or QSA projections.

Per layer and row, the hyper-connection read and write are also done as multi-row forms that are bitwise
per row: the read at `verify.cpp:1921` (`gr_read_group(1, …)`) and the residual write at `verify.cpp:1305-1314`
(`gr_write_multi` / `native_gr_post_multi`, the kernels of `include/strata/kernels/fused_gr.hpp:1-12`).

### 1.2 The window's inputs: positions and cells are staged per row

`Verifier::stage_inputs` (`verify.cpp:2717-2730`) writes, per row t:

* `h_tok_[t]` = the row's token;
* `qsa_step_fill(h_step_ + t*kStepCount, pos0 + t, s)` — the four QSA step words
  (`include/strata/kernels/qsa.hpp:156-162`): `kStepPos` = cell/position, `kStepNKv` = pos+1,
  `kStepNBid` = n_kv/idx_block, `kStepWidth` = `qsa_selection_width(n_kv,s)`;
* `h_pos_[t*n_head + h]`, `pk[t*n_head_kv + h]`, `pi[t*idx_q_heads + h]` — the RoPE positions per row,
  for the query rows, the K rows (`pos_k`, `verify.cpp:1191`) and the indexer query rows (`pos_i`,
  `verify.cpp:1192`), all consumed at `verify.cpp:1563, 1601, 1606, 1685, 1731`.

So today **position == cell == p0+t** for every row, and three separate arrays happen to be filled from
the same value. The K/V append uses `step[kStepPos]` as the *cell* (`kv_append`, `qsa.hpp:176-184`), the
RoPE uses `pos_`; the indexer uses `step[kStepPos]` for its ring slot and pooled block
(`native_qsa_indexer.cu:64, 71, 94-95`). A tree needs these three readings separated; see §2.3.

### 1.3 Full-attention (QSA) layers: the mask is a per-row cell list

Per row the layer runs, at `verify.cpp:1546-1915`:

1. indexer key projection + per-row snapshot of the indexer tail (`1622-1635`), indexer keys appended
   (`native_qsa_indexer_append_steps`, `1636-1651`), indexer query (`1652-1663`);
2. block scores over the completed blocks and block top-k (`1664-1668`; kernels
   `include/strata/kernels/qsa_select.hpp:8-17`). Block `n_bid` (the incomplete tail) is scored with the
   `dead` key and gets **+1e9 when it has cells**, i.e. the last ≤3 cells are always in the selection;
3. K/V written into the paged cache at cell `step[kStepPos]` (`1741-1790`);
4. selection resolved for KV streaming (`qsa_kv_resolve`, `1887`) and attention
   `qsa_decode_attn_batch(q, pools, sel, steps, cap, …)` (`1893-1898`). **The mask is the `ids` list**:
   the real count comes from `step[kStepWidth]` and the cells are read in ascending order
   (`include/strata/kernels/qsa_decode_attn.hpp:13-14, 48-51`).

The selection is the identity — every cell up to `n_kv` — while `n_kv < idx_top_k + idx_block − 1` =
2048 + 3 = 2051 (`qsa.hpp:127-136`), which the source states as a requirement ("Below the bound the
selection is the IDENTITY, which `topk_512` is required to reproduce exactly rather than approximately").

### 1.4 GDN (linear-attention) layers: verify leaves the state alone, commit replays a prefix

`verify_kernels.hpp:4-12` states the contract: the verify half runs all T tokens in order and writes only
the per-token outputs; the commit half replays the first `n_keep` tokens from the inputs the window kept
and writes the state, "so rejected tokens never touch the state and there is no snapshot of the 113 MB
recurrent state".

In the layer (`verify.cpp:1411-1545`):

* conv: `gdn_conv_l2_multi(conv, qkv, wc, hb, C, 2*HK, EPS, n, cs, tb, self_commit)` (`1484-1485`) —
  a 3-tap FIR over `[history(3) | qkv_0 … qkv_t]`, so `h[t]` depends on rows t−3..t−1 and its own row;
  the history is not written unless the window is a one-token self-commit (`1124`, `295-297`);
* gates: `gdn_ab_multi` / fused `gdn_conv_ab_multi` (`1478-1494`);
* recurrence: `gdn_step_norm_multi(state, hb, C, gate, beta, z, gamma, EPS, y, HK, HV, te, self_commit ? one_ : nullptr, cs, tb, …)`
  (`1538-1539`). With `n_keep == nullptr` the state is read and not written (`verify_kernels.hpp:43-45`).
* the kernel itself (`src/kernels/cuda/verify_kernels.cu:286-382`): one block per v-head, one thread per
  state column, `s[RPG]` (4) floats of state rows **in registers**, a serial loop over the window's
  tokens, and a single write-back only when committing (`verify_kernels.cu:326, 378-381`).

The commit graph (`verify.cpp:2588-2715`, launched by `commit(n_keep)` at `3382-3431`):

* `h_commit_ = [n_keep, n_keep−1, pos_0 … pos_{T−1}]`, positions of the kept rows (`3389-3391`, copied at `2605`);
* GDN: `gdn_commit_layers(…, n_keep, …)` for every layer in two launches (`2627-2632`;
  `verify_kernels.hpp:63-71`), or the per-layer pair `gdn_conv_commit` + `gdn_step_norm_multi`
  (`2673-2677`);
* QSA: the indexer tail is restored from the per-layer snapshot and the **accepted keys are re-appended
  from `commit_+2[t]`** (`2683-2693`), i.e. the indexer state after a commit is rebuilt from the accepted
  rows, not from whatever the window left;
* PLE history set to its snapshot after row `n_keep−1` (`2697`), and `ss.ple_prev` advanced on the host by
  the accepted tokens (`3432-3436`).

Nothing else of the window's state survives: K/V cells past the accepted prefix "are simply overwritten
when those positions are processed again, before any query can read them" (`verify.hpp:17-18`).

### 1.5 The accept loop, in the caller

`src/program/generate.cpp:15165-15166`:

```
int a = merged ? T - 1 : 0;
while (a < T - 1 && window[a+1] == outv[a]) ++a;
```

then `ver.commit(a + 1, err)` (`15181`), the accepted tokens are emitted (`15209-15216`), `x = outv[a]`,
`p += a + 1` (`15282-15283`). Exact-match against the window's own argmax, per row; `outv[t]` is the
argmax *after* row t, so row t+1's token is judged by row t. With `STRATA_SPEC_PROB` the first `n_q`
drafts are instead judged against the drafter's distributions (`verify.hpp:149-158`, `set_spec_q` at
`15144-15145`); rows past `n_q` stay point masses.

Per-depth statistics are already collected: `dp_tested/dp_ok` by depth (`15169-15170`, printed at
`15739-15743` under `STRATA_SPEC_DEPTH`), the suffix-drafter counters (`15167`, `15733-15735`), the
`--lookup-chain` counters (`15168`, `15736-15738`), and the top-2 diagnostic (`15171-15174`,
`15744-15748`).

### 1.6 Drafting and the cost-aware policy

`MtpDrafter::draft` (`src/core/mtp.cpp:1554-1753`) runs **one graph launch per draft**, host-synchronous:
round graph on rows `[0,T)` (`1638-1642`), then `step_exec_[j]` per draft with a host spin on `h_out_[j]`
before launching j+1 (`1688-1722`). The runner-up of each draft's head is a diagnostic only
(`record_top2`, `mtp.cpp:521-539`: a full-vocab D2H + scan). The draft layer's own attention takes an
explicit per-row id list (`window_ids` → `qsa_decode_attn_batch`, `mtp.cpp:1030-1034`).

`DraftPolicy` picks the window from measured round costs and a calibrated acceptance:
`mtp_tokens(t)/cost_ms(t)` for the MTP, `E(k)=1+q+q²+…` for lookup (`include/strata/spec/draft_policy.hpp:9-15`),
the MTP chain one draft at a time with `keep_draft` (`draft_policy.hpp:71-88`, `draft_policy.cpp:208-233`),
and the row-cost curve `kShape` measured on this card for T9..T12 (`draft_policy.cpp:13-19`:
T8 177.2, T9 215.3, T10 199.6, T11 212.3, T12 223.3 against T1 69.3).

---

## 2. What a tree needs, per layer type

Notation: a tree of T rows, row 0 = the last accepted token (the root). `parent[t]` = the row whose
output produced token t (row 0's parent is the pre-window state). `depth[t]` = its path length. The
accepted path is the walk from row 0 following the argmax at each row (§1.5 generalised).

### 2.1 Everything that is already row-local: nothing to do

Embedding gather, hyper-connection read/write (`fused_gr`, `include/strata/kernels/fused_gr.hpp:1-12`;
called per group of rows and bitwise per row), the dense projections, the router, the shared expert, the
routed experts (GPU and CPU), the head, the sampler: all depend on a row's own input and its own expert
set only. `verify.hpp:5-8` already claims per-row bitwise equality for exactly this reason, and the
multi-row forms are per-row identical ("multi-column MMVQ in exact mode"). A tree changes none of them.
The **only** row-order assumptions in the model are the ones listed below.

### 2.2 GDN layers: the conv is a 3-tap gather, the recurrence is a walk with a saved state

**Conv (`h[t]`).** Today it reads `[history | qkv_0 … qkv_t]` in order (`verify.cpp:1484-1485`), i.e.
taps t−3, t−2, t−1, t. In a tree, row t's taps are its three ancestors (or the pre-window history where
the path is shorter). Same bytes read, different addresses: this is a **parent array**, not extra work.

**Recurrence.** Today one thread owns 4 state rows of one (head, column) in registers and walks rows
0..T−1 in order (`verify_kernels.cu:322-377`). A tree needs the same walk over each root-to-leaf segment.
Because the verify half writes no state, the only thing needed is that, when the walk reaches a node, the
registers hold that node's parent's state. Two ways:

| option | extra VRAM | extra traffic per round | exactness |
|---|---|---|---|
| (a) register stack: keep `s[4]` per level on the path, push/pop at branch points | none | none | bitwise: same op order per row |
| (b) per-node state snapshot in global scratch, restore the parent's before each node | 12 × 3.12 MiB ≈ 37 MiB of scratch (one layer at a time) | 12 × 3.12 MiB × 36 layers ≈ 1.4 GB → ≈ 2.8 ms at 500 GB/s [P] | bitwise: same op order per row |
| (c) copy the full per-branch state (one session per branch, the `init_slots` machinery) | 117.7 MB per branch (`include/strata/plan/plan.hpp:71-88`: 3,145,728 B recurrence + 122,880 B conv per layer × 36) **plus a whole second KV cache**, since a slot must be "carved like the stage's own" (`verify.cpp:3465-3471`) | 117.7 MB D2D per fork ≈ 0.25 ms [P] | bitwise, but the copy is a session, not a window |
| (d) recompute the accepted path in a second linear window | none (one extra window) | +68-112 ms | exact by construction |
| (e) restrict branching to the last k rows | none | none | does not help the recurrence at all; only the QSA indexer (§2.3) |

(a) or (b) is the recommendation: depth ≤ 12 means a 12-deep stack of 4 floats per thread, or (b) if HIP
spills it. **Cost-neutral per row**, which is the important result: the recurrent layers of a tree cost
what the same number of rows costs in a linear window.

**One extra requirement for exactness, easy to miss.** `gdn_step_norm_multi` is called with
`te` (a count) and `t_begin` (`verify.cpp:1538-1539`), and the commit with `n_keep` (`2605`, `2673-2677`).
A tree's commit must replay **the path's rows in path order**, not the first n rows: rows 0..n of a tree
are not a path. That is one added `const int32_t* rows` (or a gathered copy of h/gate/beta/qkv rows) in
`gdn_commit_layers` / `gdn_conv_commit` / `gdn_step_norm_multi`.

### 2.3 QSA layers: the mask is free, the indexer is the hard part

**The attention mask is already a per-row cell list.** `qsa_decode_attn_batch` reads `ids[q*cap …]` and
the count from `step[kStepWidth]` (`qsa_decode_attn.hpp:13-14, 48-51`). A tree row's visible set is
"its ancestors", a list the host can write (≤12 rows × `cap` = 2051 int32 = 98 KB per layer, 1.2 MB per
window across the twelve QSA layers; over PCIe that is ≈ 0.1 ms per window [P]). So the mask needs **no
new attention kernel**, provided the selection step knows the ancestors.

**The positions are already per-row.** Row t's RoPE position comes from `pos_` (`verify.cpp:1191-1192`,
`1731`, `1601-1606`), and the cell comes from `step[kStepPos]`. Today they are filled from the same value
(`2726-2729`); a tree makes them different: `pos = depth[t]`, `cell = t` (the row's own K/V cell).

**The blocker: the indexer pools by position.** `native_qsa_indexer.cu:60-117`: `slot = pos % 4` for the
1.5 KB tail ring, and on every 4th position the pooled key
`pooled[pos/4] = rope(rms_norm(mean(key[pos−3..pos])), at position pos_base + 4·(pos/4))`
(`:71-112`, and the contract in `qsa.hpp:222-241`). Two rows at the same depth write the same ring slot
and the same pooled block, and a block that "completes" during the window mixes rows of different
branches. Consequences, precisely:

* **context + window < 2051 cells** (`qsa.hpp:127-136`): the selection is the identity, `pooled` is never
  read for scoring, and the ancestors-only id list *is* the linear row's selection — the same cells, in
  the same ascending order, through the same kernel with the same `cap_`. **Bitwise exact.** The pooled
  table is still written wrongly during the window, but the commit restores the tail from the snapshot and
  re-appends the accepted rows' positions (`verify.cpp:2683-2693`), so the *state* after commit is exactly
  the linear one.
* **longer context**: the block scores of the ≤3 blocks that the window touches are contaminated, so the
  selected set can differ from the linear one, and the row is no longer bitwise. Options:

| option | extra VRAM | cost per round | exactness |
|---|---|---|---|
| (f) branch only at cells < 2051 (short-context trees) | none | none | bitwise, as above |
| (g) per-branch indexer state: its own tail/dead/`pooled` (4,194,816 B per layer at 32K cells → 50 MB per branch; 12.5 MB at 8K) | 50 MB / branch | fork copies the parent's pooled table: 50 MB D2D ≈ 0.1 ms [P]; the append runs per branch | bitwise, if the branch's own table is appended with its own positions |
| (h) accept numeric divergence | — | — | **not allowed** (greedy output must be identical) |
| (i) recompute the accepted path in a linear window (option (d)) | none | +1 window | exact by construction |

**The K/V cache and the commit.** With `cell = row`, an accepted path's cells are p0, p0+1, p0+2 (shared
prefix) then p0+3 (branch A1) then p0+8 (A2, because branch B's rows sit in between). A cell must mean a
position for the *next* window. Two ways, both cheap:

* re-append the accepted rows' K/V at cell = position at commit (the row values are still in `kcur_`/`vcur_`,
  `verify.cpp:877`), as the commit already does for the indexer's keys (`2683-2693`); or
* copy the cells (`kv_append_step` is a per-cell scatter, so either is one small launch).

Cell writes past the accepted prefix are already harmless (`verify.hpp:17-18`).

**PLE history.** The n-gram rows are built on the host, in one pass, with `prev` advanced per row
(`verify.cpp:2899-2906`) — a linear assumption. A tree needs `prev[t] = the tokens of rows parent[t] and
grandparent[t]`: a T×2 int32 table. Ten lines.

**Sampler / penalties.** `penalty_rows` builds one history row per window row assuming the row's drafts
are the rows before it (`verify.hpp:138-143`, `generate.cpp:15127-15131`). For a tree the row's history is
its *path*, not the rows before it. Either build the rows host-side from the path (simple) or fall back to
a serial window when `penalty_last_n > 0` (the pipeline already does exactly that for penalties,
`generate.cpp:14286-14288`).

### 2.4 Summary of §2

| part | change | exactness today's kernels |
|---|---|---|
| rows, projections, MoE, head, hc | none | exact |
| GDN conv | `parent[3]` per row instead of the previous 3 rows | exact (same reads) |
| GDN recurrence | walk per path, register stack (a) or per-node scratch (b) | exact (same op order) |
| GDN commit | replay the path's rows, not rows 0..n−1 | exact |
| QSA positions/cells | separate `pos = depth`, `cell = row` | exact |
| QSA mask | host-written ancestors id list per row | exact (same kernel, same set, same order) |
| QSA indexer | short context: nothing; long context: per-branch pooled table (g) or recompute (i) | exact with (g)/(i), **not** with the shared table |
| PLE history, penalties | per-path `prev[2]`, per-path penalty rows | exact |
| accept loop | walk the tree by `outv`, commit that path | exact |

---

## 3. MoE / expert side: what branching does to `s(T)`

The window's expert cost is **the union of the rows' missed experts served by the CPU**
(`verify.hpp:10-11`: "the union of the T tokens' missed experts on the CPU"), measured there as 1.75×
one token's misses at T=2, 2.4× at T=3, 3.05× at T=4. Two facts drive what a tree does to that union:

1. The CPU pool decodes an expert's weights **once for all the rows of its group** (`native_expert.cpp:296-300`,
   "the multi-token kernels decode the weights once for all tokens: 2.0-2.4x ggml-cpu at three tokens"),
   and a window's groups hold ~1.4 tokens per expert (`native_expert.cpp:356-358`). So cost ≈
   `distinct missed experts` × (weights) + `rows` × (per-row FLOPs), with the first term dominant on this
   card.
2. A chain's rows are *consecutive tokens of real text*: their routing overlaps heavily, which is exactly
   why 4 rows cost 3.05× one row and not 4×. **A tree's rows at the same depth are different tokens**
   (different continuations), so their routing is far less correlated; the union per layer approaches
   `min(rows × k, n_expert)` with little reuse, i.e. the tree's expert diversity at T=12 is closer to a
   chain's at T≈16-20 than at T=12 [P — the mechanism is certain, the factor is not].

So the tree pays a **second** penalty, on the term the round is already bound by. `s(T)` for a tree of T
rows should be modelled as `s_chain(T')` with `T' ≈ 1.3-1.6·T` until measured. At the measured slope
(§5: 12-14 ms per row) that is +50-90 ms on a 12-row window, on top of the mask work.

Measurement, already built: `STRATA_ROUTE_STATS` reports "distinct experts per layer" and "new per row"
(`verify.cpp:2381-2407`, counters at `verify.hpp:369`, `524-525`) — currently for T ≤ 8 (`rs_dev_` is
`[9 T][layers][8 rows]`, `verify.hpp:524`), so it needs its row dimension raised to 12 for this work
(a one-line change to the array and the report loop). `STRATA_DECODE_TIMING` already prints the CPU pool's
ms per layer-window and its entry count (`generate.cpp:15296-15300`).

---

## 4. Drafting: where branches come from, and a shape policy driven by the measured costs

**Branch sources that already exist:**

* **MTP top-2 at a node.** The runner-up is free from the same head logits: `record_top2`
  (`mtp.cpp:521-539`) keeps the second-best id of the row's logits. It is a *host* full-vocab D2H + scan —
  diagnostic-grade. Production needs a device top-2 (extend `argmax_rows`,
  `verify_kernels.hpp:173-178`, to keep two; ~50 lines, same kernel shape).
* **Prompt lookup.** `SuffixDrafter::propose` (`include/strata/spec/suffix_drafter.hpp:31`) — no weights, no
  GPU, microseconds; its continuation is a whole chain, not one token. Its acceptance per match-length
  bucket is already learned (`draft_policy.cpp:42-45`, priors 0.75/0.88/0.93/0.96).
* **A branch's continuation** costs one `step_exec_[j]` launch per node, host-synchronous
  (`mtp.cpp:1688-1722`). A tree with T rows has T−1 nodes below the root, exactly like a chain: **a tree
  gets no drafting discount for the same row count** (it does get a *shallower* chain, so fewer nodes if
  the window is the same depth).

**Shape policy.** The existing `DraftPolicy` already answers "which rows to verify" by E/cost
(`draft_policy.cpp:129-161`, `208-233`). A tree adds one dimension — *shape* — and the same E/cost
comparison decides it, with `S_d` = P(some node at depth d is on the model's path):

```
A        = p + (1-p)·h            per-level "top-2 covers the truth" probability
                                 (p = the MTP's measured acceptance at that depth, h = P(runner-up is
                                  the model's token | top-1 is not); h is what Stage 0 measures)
S_0 = 1, S_d = A^d · c_d         c_d = fraction of level d covered by the rows left over
E_tree(T) = Σ_{d≥0} S_d;  E_chain(T) = 1 + Σ_{i=1}^{T-1} p^i
value = E / cost_ms(rows)        (cost_ms already exists: draft_policy.cpp:47-59)
```

Two shapes matter, and they are not the same animal:

* **dense top-2** (branch at every node): rows grow as 2^d, so a T-row window reaches depth ⌊log₂(T+1)⌋.
* **sparse** (a spine = the MTP chain, siblings only at the depths where the drafter is least sure): depth
  costs one row, and a sibling earns one token with probability `(1−p_i)h_i`. §5.4 prices it and shows the
  placement is a sort by `(1−p_i)h_i` rather than a search; a **lookup** draft is the strongest sibling,
  since it carries its own continuation.
* **fork** (one branch point, both sides are chains, e.g. MTP chain vs lookup chain): rows grow linearly
  in depth, and both branches contribute survival, so `E = 1 + p·(1+…+p^{m−1}) + q₂·(1+…+p_L^{k−1})` where
  q₂ is the mass the fork token really has (p + q₂ ≤ 1 for two tokens at the same position). The fork is
  the sparse form with one branch of several rows.

§5 shows the dense tree loses, the sparse form gains at most 9-19% over the wide chain it competes with,
and the fork nearly breaks even; the *decisive* number for all three is `h`.

---

## 5. Quantitative ceiling with our numbers

### 5.1 The measured cost curve

`s(T)`, the verify window's milliseconds per round, T = 1..12:

| T | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ms | 68 | 72 | 92 | 112 | 142 | 140 | 162 | 178 | 212 | 197 | 212 | 222 |

T1..T8 are the three runs in `.tree-notes/frozen_rx6800xt.txt` (66.8-67.7, 72.1-74.0, 93.6-94.8,
111.9-112.6, 141.9-143.9, 139.6-141.2, 163.9-165.9, 177.8-181.0); T9..T12 are the RX 6800 XT figures in
`src/spec/draft_policy.cpp:13-18` and match the brief. Marginal row: (222−68)/11 ≈ **14 ms**, with the
odd/even wiggle the engine's own comment describes (`draft_policy.cpp:15-17`: an odd width costs more than
the even one below it — 212 at T9 against 197 at T10).

These are the *window's* numbers; a full round also pays the draft and the commit, which
`STRATA_DECODE_TIMING` reports separately (`generate.cpp:15294-15300`, `dt_run`/`dt_commit`/`dt_draft` at
`15230`). So the table's ms/token is a *lower* bound on the round's, which matters for the reconciliation
below: the observed 26-30 tok/s needs the acceptance to be *above* 0.68, not below.

### 5.2 The chain

`E(T) = 1 + Σ_{i=1}^{T-1} p^i`, and `ms/token = s(T)/E(T)`.

| T | E(chat, p=.68) | ms/tok | tok/s | E(code, p=.93) | ms/tok | tok/s |
|---|---|---|---|---|---|---|
| 1 | 1.00 | 68.0 | 14.7 | 1.00 | 68.0 | 14.7 |
| 2 | 1.68 | 42.9 | 23.3 | 1.93 | 37.3 | 26.8 |
| 3 | 2.14 | 42.9 | 23.3 | 2.79 | 32.9 | 30.4 |
| 4 | 2.46 | 45.6 | 21.9 | 3.60 | 31.1 | 32.1 |
| 5 | 2.67 | 53.2 | 18.8 | 4.30 | 33.1 | 30.2 |
| 6 | 2.82 | 49.7 | 20.1 | 4.94 | 28.3 | 35.3 |
| 7 | 2.91 | 55.6 | 18.0 | 5.54 | 29.2 | 34.2 |
| 8 | 2.98 | 59.7 | 16.8 | 6.10 | 29.2 | 34.3 |
| 9 | 3.03 | 70.1 | 14.3 | 6.62 | 32.0 | 31.2 |
| 10 | 3.06 | 64.4 | 15.5 | 7.11 | 27.7 | 36.1 |
| 11 | 3.08 | 68.9 | 14.5 | 7.56 | 28.1 | 35.6 |
| 12 | 3.09 | 71.8 | 13.9 | 8.01 | 27.7 | 36.1 |

**Reconciliation note (must be settled in Stage 0).** At p = 0.68 and T = 4 the table gives 21.9 tok/s,
while the brief reports 26-30 tok/s. The two are consistent only if the *shallow* per-draft acceptance is
higher than 0.68 (at a = 0.80, E(4) = 3.04 → 27.2 tok/s; at 0.82 → 27.9). The 68% is therefore very likely
an average over depths, not the shallow rate that decides the window size. `STRATA_SPEC_DEPTH=1` already
prints accepted/tested per depth (`generate.cpp:15169-15170, 15753-15759`) — that is the number the model
needs, and it changes nothing in the verdict (§5.3 holds for p = 0.68 and for p = 0.8 alike). The table above
keeps one constant `p` so that it can be checked by hand; **§5.4 replaces it with the measured per-depth
curve `p_i`**, which is what decides the sparse shapes.

### 5.3 The dense tree's ceiling

A top-2 tree of T rows has depth ⌊log₂(T+1)⌋, so it can commit at most `1 + ⌊log₂(T+1)⌋` tokens even with a
perfect cover:

| T rows | 4 | 8 | 12 | 15 | 31 |
|---|---|---|---|---|---|
| oracle tokens | 3 | 4 | 4 | 5 | 6 |
| s(T) ms | 112 | 178 | 222 | – | – |
| oracle ms/token | 37.3 | 44.5 | 55.5 | – | – |
| oracle tok/s | 26.8 | 22.5 | **18.0** | – | – |

With a realistic cover (A = p + (1−p)h, c₃ ≈ 0.6-0.7 for the 12-row shape 1+2+4+5):

* chat, p = 0.68, h = 0.5 → A = 0.84 → E = 1 + 0.84 + 0.706 + 0.415 ≈ **2.96** at 222 ms = 75.0 ms/token
  = **13.3 tok/s**, against 23.3 tok/s for the T=3 chain and 21.9 for the T=4 chain this machine runs;
* chat, oracle cover A = 1 → 3.63 tokens = **16.3 tok/s** — still 30% below the T=3 chain, because the
  chain's depth is worth more than the tree's breadth at this acceptance;
* code, p = 0.93: the chain at T = 10 commits 7.11 tokens in 197 ms (27.7 ms/token); the tree's absolute
  maximum at 12 rows is 4 tokens (55.5 ms/token). **The tree is 2.2x worse and cannot be fixed by any
  cover.**

**Break-even, stated as a condition on the drafter.** At fixed T the tree wins iff `Σ A^d·c_d` beats
`Σ p^i`:

* T = 12, p = 0.68: need **A ≈ 0.87-0.91**, i.e. h ≈ 0.60-0.70 (the runner-up must be the model's token
  60-70% of the times the top-1 is not; the range is the coverage of the third level, c₃ = 0.7 down to
  0.5). Plausible in code and in lists, not in prose;
* T = 12, p = 0.93: impossible (even A = 1 gives 3.6 tokens against 8.01);
* in general the dense tree pays only when `p` is low and `h` is high: at p = 0.5, h = 0.9 (A = 0.95) the
  12-row tree gives 3.4 tokens against the chain's 2.0 — **+70%**. That is the regime of a *weak but
  well-ranked* drafter.

**But clearing that bar is only a tie with the 12-row chain, and the 12-row chain is not the window this
machine wants.** At p = 0.68 the best chain is T = 3 (2.14 tokens in 92 ms, 23.3 tok/s) and the tree that
merely ties the *twelve*-row chain runs at 13.3-16.3 tok/s. A tree would have to beat the chain at T = 3-4,
i.e. commit ≈ 2.5 tokens in ≈ 92-112 ms — which a 12-row window cannot do at any cover (its own oracle is
3.6 tokens at 222 ms).

**The fork (one branch point, both sides chains)** is the strongest shape and still not enough.
p = 0.68, q₂ = 0.25, p_L = 0.85, rows 1+5+6 = 12: E = 1 + 0.68·2.67 + 0.25·4.15 = **3.85** at 222 ms =
57.7 ms/token = **17.3 tok/s**. That beats the 12-row chain (3.09) and today's `--lookup-chain` layout
(MTP 4 then lookup 7: 3.49; the fork needs only q₂ ≳ 0.16 to beat it), but it loses to the T=4 chain
(2.46 tokens in 112 ms = 45.6 ms/token) and shrinks to a tie at 7 rows (root + 2 + 4: 2.94 tokens in
162 ms = 55.1 ms/token, against the 7-row chain's 2.91 at 55.6). **At this acceptance every window wider
than four rows loses, whatever its shape.**

### 5.4 The sparse tree: a spine, and siblings only where the drafter is least sure

§5.3 spends a row on breadth at *every* node. The shape EAGLE-2, Sequoia and SpecInfer build instead is
sparser: the **spine is the MTP chain** (depth comes for free, one row per depth) and the **sibling rows go
only to the depths where the drafter is least sure** — chosen per round from the drafter's own
probabilities, not fixed in the engine. Sparse trees are also the only kind that can include a **lookup
branch**, because the suffix drafter proposes a whole chain and not a single token. The row count is the row
budget, so the window costs what a chain of the same width costs — before §3's expert-union penalty; only
the distribution of depth changes. This section replaces one constant `p` with the measured per-depth curve
`p_i` and the measured runner-up rates `h_i`, which is what Stage 0 now measures.

**What a row is worth.** With `Q_d = p_1·…·p_d` (the chance the chain reaches depth `d`), and rows counted
from the root:

| row spent on | adds to E | per row |
|---|---|---|
| the spine at depth d | `Q_{d−1}·p_d` — the token at that depth, and the spine stays alive | `Q_{d−1}p_d` |
| a runner-up sibling at depth d | `Q_{d−1}(1−p_d)·h_d` — **its own token only** | `Q_{d−1}(1−p_d)h_d` |
| a lookup sibling's chain, k rows from depth d | `Q_{d−1}(1−p_d)·q_d·Σ_{j<k} p_L^j` | the same / k |

The second row is the structural point §5.3's fork formula hides: **a sibling that leaves the spine earns
one token and then stops.** The rows below depth d in the window continue the *spine's* token, so they say
nothing about the sibling's continuation; only a lookup sibling carries a continuation of its own, because
its tokens do not come from the model. A runner-up branch of k > 1 rows is therefore a *drafting* question
(a new MTP walk down the branch), not something a window shape can give for free.

**Placement is a sort, not a search.** Every candidate row at depth d shares the factor `Q_{d−1}`, so the
best placement at a fixed spine length is the depths with the largest `(1−p_d)h_d` (or the best lookup chain,
when `q_d Σ p_L^j` beats it). The best spine length is where the spine's own marginal `p_L` falls below the
best sibling's: shorten the spine while `(1−p_L)h_L > p_L`, and no further. So `tools/tree_gate.py` does not
have to search a tree space: it enumerates the spine length, sorts the depths once, and adds the best
branch.

**At a uniform p a sibling can never pay.** A leaf beats the last spine row iff `(1−p)h > p`, i.e. `h >
p/(1−p)`. At p = 0.68 that needs h > 2.1 and at p = 0.93 h > 13.3 — neither exists. So with one constant
acceptance the sparse family collapses to the chain, which is §5.3's result reached from the other side. The
reason Stage 0 must measure `p_i` per depth is exactly that this test is not uniform: the rows at the bottom
of a long spine are worth `Q_{L−1}p_L`, which decays by a factor p per depth, while a shallow sibling is
worth `(1−p_d)h_d Q_{d−1}`. If the measured curve falls off (0.8, 0.7, 0.6, 0.5, …) then past some depth a
sibling near the root is worth more per row than a row at the bottom, and the best shape is a *shallow*
spine with a few siblings. For code (p ≈ 0.93 at every depth) the spine always wins: each sibling costs 0.93
of a token to buy at most 0.07·h.

**Numbers, on the measured s(T) of §5.1 and the +30% expert-union penalty of §3** (uniform p, so that they
can be checked by hand; T = 12, the tree's cost 223.3 + 0.30·(223.3 − 66.9) ≈ 270 ms, the chain's 223 ms.
The code row uses p = 0.93 at every depth, which sums to 8.31 rather than §5.2's 8.01: those rows drift
below a single geometric ratio and the exact sum is what a per-depth curve needs):

| regime | 12-row chain | best sparse, runner-up siblings | best sparse, lookup siblings |
|---|---|---|---|
| chat, p 0.68, h 0.5, q 0.9 | 3.09 tokens, 72.2 ms/tok | spine 7 + 4 leaves: 3.38, 80.0 ms/tok | spine 7 + 4: 3.69, 73.2 ms/tok |
| code, p 0.93, h 0.5, q 0.9 | 8.31 tokens, 26.9 ms/tok | the chain itself (no sibling pays), 32.5 as a tree | the chain itself |
| weak drafter, p 0.5, h 0.9 | 2.00 tokens, 111.7 ms/tok | spine 6 + 5 leaves: 2.87, 94.1 ms/tok | same order |

So the sparse form buys **+9%** tokens over the twelve-row chain with runner-up siblings and **+19%** with
lookup siblings, in the chat regime — and it pays exactly for them: at the +30% expert-union penalty the
best of the three is a **tie** with the twelve-row chain (73.2 against 72.2 ms/token), and both are 1.7× the
43.5 that the two-row chain this machine actually runs costs. The weak-drafter regime is the one case where
the shape works as designed — spine 6 with five siblings, +43% tokens over the chain of the same width and
94 against 112 ms/token for it — and it still loses 1.9× to the two-row chain, because breadth cannot pay
for the rows it spends while a row costs 14 ms. Code is hopeless in every shape: each sibling spends 0.93 of
a token to buy at most 0.07·h.

### 5.5 Verdict

**Trees do not pay on this machine, in either regime, and the reason is structural rather than a
tuning miss:**

1. **Rows are the scarce resource and their cost is linear** (12-14 ms each). Every shape that spends
   rows on breadth loses depth, and depth is what earns tokens: expected committed tokens are additive in
   depth (`Σ S_d`), while breadth only multiplies a level's reach by A ≤ 1. A sibling row that leaves the
   spine is worth at most `(1−p_i)h_i` of a token (§5.4), against `Q_{i−1}p_i` for the spine row it replaces.
2. **The 12-row cap** (`kVerifyMaxT`, `verify_kernels.hpp:23`) caps a top-2 tree at depth 3 — 4 tokens with
   a *perfect* cover, 2.96 with a realistic one, i.e. a tie with the twelve-row chain at best — while the
   chain's own optimum at p = 0.68 is T = 3-4 (2.14-2.46 tokens in 92-112 ms) and at p = 0.93 is T = 10-12
   (7.1-8.0 tokens).
3. **The tree's extra work is on the side the round is bound by**: masked attention plus a fatter
   distinct-expert union on the CPU (§3), i.e. the tree's `s(T)` is *above* the chain's at equal T.
4. **The sparse form does not rescue it.** It is the best tree this cost model can build (it also needs no
   per-branch indexer state, since every sibling is a leaf or a lookup draft), and at 12 rows it is worth
   +9% over the twelve-row chain with runner-up siblings and +19% with lookup siblings (§5.4) — which,
   once the +30% expert-union penalty is priced in, is a *tie* with that chain at 73 ms/token against the
   43.5 the two-row chain already runs.
5. **What actually limits chat here is chain decay at a 12-14 ms row price**, and the answer to that is
   *fewer, narrower rounds* (T = 2-4, 42-46 ms/token), not more rows. For code, the answer is *wider
   chains* (T = 10-12), which the branch already supports (`--spec 9..12`, `docs/DETAILS.md:315-324`) —
   with no tree machinery at all.

The one condition that would reverse this: a drafter with low per-position acceptance and a very
informative runner-up (p ≈ 0.5, h ≥ 0.9). That is a property of the *draft head*, and it is measurable
with the same Stage-0 instrument (a smaller/quicker draft head — `--mtp-q4`, a narrower
`--mtp-draft-vocab` — could plausibly move p down while keeping the true token in the top-2). If Stage 0
finds that regime on this card, re-run this analysis before writing any kernel; the tree would then be
worth its cost. Stage 0 now computes all of §5.2-5.5 from the measured counters (`tools/tree_gate.py`,
§6 Stage 0).

---

## 6. Staged plan, each step with a parity test and a measurement gate

Every stage ends with a gate that can stop the work. Nothing below is written yet.

### Stage 0 — measure, decide (no kernel code; expected cost: one afternoon)

**0a. Zero-code.** On one greedy chat prompt set and one code prompt set, `--serve --spec 4` vs `--spec 8`
vs `--spec 12` (the branch's H-LW path), with:

* `STRATA_SPEC_DEPTH=1` — accepted/tested per depth (`generate.cpp:15169-15170`, `15739-15743`). Gives the
  `p_i` curve the ceiling model needs, and settles the 68%-vs-26-30-tok/s reconciliation (§5.2).
* `--suffix-draft 3 --lookup-chain K` — the suffix and chain counters (`15733-15738`), i.e. `p_L` and the
  match-length distribution.
* `STRATA_DECODE_TIMING=1` — `ms/window`, and the CPU-pool ms and entry count per layer-window
  (`generate.cpp:15294-15300`).
* `STRATA_ROUTE_STATS=1` — distinct experts per layer and new-per-row, T = 1..8 (`verify.cpp:2381-2407`).
* `STRATA_VERIFY_PROFILE=1` — GPU stage times per window, per T (`verify.hpp:364-370`,
  `profile_by_t_report`).

**0b. Ten lines of diagnostic** (the only code in Stage 0, in the diagnostic path — now written, see
`.tree-notes/STAGE0.md`): `MtpDrafter::record_top2` **existed with no caller in this tree**
(`mtp.cpp:523-541`; `top2_` was only ever read at `mtp.hpp:72` and written inside it), so
`STRATA_MTP_TOP2=1` printed `0/0`. The call now sits after the draft step's `h_prob_` read
(`mtp.cpp:1712` and `1731`) and `t2_hit/t2_rej` (`generate.cpp:15171-15175`) are the measured `h_i` per
depth. Two things about the instrument, both in the code's comments:

* the runner-up is the second best of the step's own head logits, so with the flag on the drafts run one
  step at a time (the pipelined branch overwrites `head_logits_` row 0 with the next step) — the same
  drafts, a slower round: **rates only, never a timing run**;
* it costs a full-vocab D2H + scan per draft, and the counter skips a depth the round did not draft
  (`top2(j) < 0`) instead of counting it as a miss.

Both `STRATA_SPEC_DEPTH` and this now print one line per depth, in the same form from `--serve` (at the end
of every request) and from a CLI run (at the end of the run), so the numbers can be read off a server log:

```
strata serve: spec depth 3: tested 640 accepted 512 p=0.8000 rejected 128 runnerup 96 h=0.7500
```

**Gate 0 (GO/NO-GO).** `tools/tree_gate.py` does the arithmetic of §5.2-5.5 on the measured counters and the
measured `s(T)`:

* `E_chain(best T)`, `E_dense(T)` and the best sparse tree per row budget (§5.3, §5.4);
* GO to Stage 1 only if a tree's `E/E_chain > 1.10` **and** its ms/token beats the best chain's, using
  the measured `s(T)` and a +30% expert-union penalty for the tree (§3);
* GO to the fork arm (Stage 4', lookup only) if a fork with a lookup branch clears the best `--spec`
  chain on ms/token by the same margin;
* besides the verdict it prints the `h` a tree would need to tie the best chain, which is the number to aim
  a future draft head at.

With today's numbers this gate answers **NO-GO** (a dense tree needs A ≈ 0.87-0.91 at T = 12 before it even
ties the twelve-row chain, the sparse form gains +9% to +19% tokens over that chain and the expert-union
penalty turns the gain into a tie at 73 ms/token, and the twelve-row chain is itself worse than T = 3-4 for
chat — §5.2-5.4). The honest expected outcome is that Stage 0 ends the project, at a cost of one afternoon
and ten lines in a diagnostic path.

### Stage 1 — row-indexed plumbing with a degenerate (linear) tree

Make the window take `parent[]` and `depth[]`, use them for positions, cells, PLE `prev`, and the
attn id list — with the tree set to the identity chain (`parent[t] = t−1`).

* Files: `src/core/verify.cpp` (`stage_inputs` `2717-2730`; PLE rows `2899-2906`; the QSA call sites
  `1664-1668`, `1875-1898`), `include/strata/kernels/qsa.hpp` (a `qsa_step_fill_tree`, keeping the
  single-writer rule of `qsa.hpp:149-151`), `src/core/verify.hpp` (staging buffers).
* Parity: 200 greedy windows must be token-identical to today, and `STRATA_STATE_HASH` equal at the end
  of the request (the same check the H-LW note asks for against the serial loop,
  `.tree-notes/H_LW_FIX2.md:115`).
* Gate: `s(12)` within 2% of today's 222 ms. If the identity tree already costs more than 2%, stop —
  the mask work is not free.

### Stage 2 — GDN tree: conv parents, walked recurrence, path commit

* Files: `src/kernels/cuda/verify_kernels.cu` (`gdn_conv_l2_multi` at `1024`; `gdn_step_norm_multi_kernel`
  at `286-382`; `gdn_commit_layers`/`gdn_step_norm_multi` commit path), `src/core/verify.cpp`
  (`capture_commit` `2588-2715`, the calls at `1462-1485`, `1507-1539`, `3382-3431`), `verify_kernels.hpp`.
* Parity: (i) identity tree == today, byte for byte (state hash after every window); (ii) a two-branch
  tree with **forced** drafts (`--spec-oracle`, the file-driven drafter already used for the exactness
  test, `generate.cpp:651-655`) must equal a `--spec 1` run of the winning path, token for token and
  state-hash for state-hash. This is the test that proves "a branch computes exactly the linear window of
  its path".
* Measure: the recurrence's extra traffic (option (b): expect ≈ +2.8 ms; option (a): ≈ 0) and `s(T)` at
  T = 8/12 with a tree vs the same rows as a chain.
* Gate: exactness must be perfect on both tests; cost must stay within 5% of the chain at equal T.
  Anything else stops the work before the QSA layer is touched.

### Stage 3 — QSA tree: cells vs positions, host id lists, K/V compaction at commit

* Scope: contexts **< 2051 cells** only (option (f), §2.3) — refuse a tree window above that and fall back
  to a linear window for that round (one line, the way `--pipeline-windows` refuses on penalties,
  `generate.cpp:14286-14293`).
* Files: `src/core/verify.cpp` (`stage_inputs`, the K/V append at `1741-1790`, the selection at
  `1664-1668` bypassed by the host list, attention `1893-1898`, `capture_commit` `2683-2693`),
  `src/core/verify.hpp` (a mapped `sel` staging buffer).
* Parity: same as Stage 2 plus a QSA-specific check — for each row, `copy_logits` (`verify.hpp:107-108`) of
  the tree row against the logits of the same token in a linear window; identical floats, not just
  identical argmax.
* Gate: identical tokens on 200 windows; `s(T)` overhead ≤ 3%; and a *negative* test — a window at
  3000 tokens of context must refuse the tree (proving the guard).

### Stage 4 — drafting and the shape policy (only after Stage 0 says a shape can pay)

* Device top-2 for the draft head (extend `argmax_rows`, `verify_kernels.hpp:173-178`), a tree draft walk
  reusing `step_exec_` per node (`mtp.cpp:1688-1722`) with `mtp_select`'s row index as the parent
  (`verify_kernels.hpp:155-159`), and a `DraftPolicy` shape decision on top of `keep_draft`
  (`draft_policy.cpp:208-233`) with the E/cost of §4.
* Files: `src/core/mtp.cpp`, `include/strata/core/mtp.hpp`, `src/spec/draft_policy.{hpp,cpp}`,
  `src/program/generate.cpp` (the accept walk at `15165-15166` and the counters at `15167-15174`).
* Gate: tokens per round and tok/s against the current policy on the same prompts, plus
  `STRATA_DRAFT_TIMING` (`mtp.cpp:1524-1543`) to show the drafting cost did not grow.

### Stage 5 — long-context exactness, if Stages 0-4 ever got this far

Either the per-branch pooled indexer table (option (g): 4.2 MB per layer per branch at 32K cells) or the
recompute window (option (i)). Both are only worth starting if Stage 0 found a shape with a real margin.

### Risk table

| stage | main risk | stop rule |
|---|---|---|
| 0 | `record_top2`'s full-vocab D2H makes the round look slow; h measured on a *perturbed* run | use it only for rates, never for timing; cross-check h against the `--mtp-q4` / narrower-vocab arms |
| 1 | the identity tree already costs more than 2% | stop |
| 2 | HIP spills the register stack (option (a)) | fall back to (b), budget +2.8 ms [P] |
| 3 | the cell/position split breaks the indexer's tail/pooled invariants silently | the `copy_logits` float check and a 3,000-token negative test |
| 3 | long contexts silently take the inexact path | hard guard on `p0 + T < 2051`, and a counter in the log |
| 4 | drafting cost per node erases the gain | measure `dt_draft` before and after |
| 5 | 50 MB/branch at 32K context evicts experts | measure the hit rate (`GET /metrics` `hit_rate`) |

---

## Appendix — quick reference

* Window capacity: `kVerifyMaxT = 12`, `kMtpMaxT = 8` — `include/strata/kernels/verify_kernels.hpp:21-26`.
* Geometry that sets every cost here — `include/strata/core/geometry.hpp`: 48 layers, every 4th QSA
  (`:25-26, 66-67`), GDN `S=128, h_v=48, d_conv=4, C=10240` (`:31-36`), `idx_block=4`, `idx_top_k=2048`
  (`:45-46`), 512 experts × top-10 (`:53-55`).
* Recurrent state per sequence: 3,145,728 B recurrence + 122,880 B conv per GDN layer × 36 = 117.7 MB
  (`include/strata/plan/plan.hpp:71-88`); KV + indexer ≈ 13 KB per token, so ≈ 104 MB at 8K and ≈ 418 MB
  at 32K (`plan.hpp:91-99`, `kv_group = 64` at `:28`).
* Diagnostics used above: `STRATA_SPEC_DEPTH`, `STRATA_MTP_TOP2`, `STRATA_DECODE_TIMING`,
  `STRATA_VERIFY_PROFILE`, `STRATA_ROUTE_STATS`, `STRATA_DRAFT_TIMING`, `STRATA_COMMIT_TIMING`,
  `STRATA_STATE_HASH`, `STRATA_SPEC_T_CYCLE`, `STRATA_IQ_MT_MIN` (for reproducible CPU expert rows,
  `docs/DETAILS.md:326-330`).
* Stage 0's two artifacts: `tools/tree_gate.py` (the arithmetic of §5.2-5.5 on the measured counters, and
  Gate 0's verdict) and `.tree-notes/s_table_t12.txt` (the measured `s(T)`, T1..T12, in
  `.tree-notes/frozen_rx6800xt.txt`'s format). How to run them: `.tree-notes/STAGE0.md`.
