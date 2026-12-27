// include/strata/kernels/minilora.hpp - "Dynamic minilora": many small low-rank parts of one model, one of them open (tests: up to eight).
//
// Each fact f has a key (w_f, b_f) and, in layers [first, first + n_layers), a pair (A, B) on the attention half's last matrix
// (GDN ssm_out, QSA attn_output).  While the prompt is read, every token's input x of layer `gate_layer`'s FFN is scored,
// s_f = w_f . x / |x| + b_f, and the highest score of the prompt is kept with its fact.  From the prompt's LAST token on, when that
// score is over `cut`, the block's output y gets y += B (A k), k being the last matrix's own input.  All of it - keys, choice and
// parts - runs in the model's own graph on the device: nothing on the host looks at the text or decides.
// Wide keys (file MINILOR2): x is replaced by [x, relu(R x)], R fixed and the same for every fact; the rest is unchanged.
// STRATA_MINILORA_SWITCH (tests) opens several, lets the keys go on along the reply (only over kept tokens, a window later),
// or names the facts to open.
// STRATA_MINILORA=<file> loads it; without it nothing changes.  A single GPU, one conversation at a time.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace strata::kernels {

struct MiniloraInfo {
    int gate_layer = -1, first = 0, n_layers = 0, rank = 0, n_facts = 0, wide = 0;
    int64_t n_embd = 0, n_in = 0;
    bool loaded = false;
    bool gates(int64_t l) const { return loaded && l == gate_layer; }
    bool covers(int64_t l) const { return loaded && l >= first && l < first + n_layers; }
};
const MiniloraInfo& minilora();

/// Reads the file (written by latent-transfer's tools/minilora_pack.py) and uploads it to the current device.
bool minilora_load(const std::string& path, int64_t n_embd, int64_t n_layers, std::string& err);

/// Before a request's first token: its prompt length, and whether the parts may open at all.  Synchronizes the device.
void minilora_begin(int64_t n_prompt, bool on);
/// After a request: the open facts' ids, joined by commas ("" = shut), the best score, the rows the parts were applied to.  Synchronizes the device.
std::string minilora_report(float& score, long long& rows);

/// Layer gate_layer's FFN inputs of T tokens (row stride n_embd).  pos: device int32 positions with stride pos_stride, or null = p0 + t.
void minilora_gate(const float* x, int64_t T, const int32_t* pos, int pos_stride, int64_t p0, void* stream);
/// The part of `layer` on T rows: k float (row stride ldk), or k_half in fp16; y has row stride n_embd.
void minilora_apply(int64_t layer, const float* k, const uint16_t* k_half, int64_t ldk, float* y, int64_t T, const int32_t* pos,
                    int pos_stride, int64_t p0, void* stream);

}  // namespace strata::kernels
