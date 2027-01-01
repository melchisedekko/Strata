// include/strata/core/dense_adapter.hpp - LoRA adapters merged into the native projections while they load.
//
// The adapter files are llama.cpp's (`general.type` adapter, `adapter.type` lora, `blk.<l>.<matrix>.weight.lora_a` /
// `.lora_b`, F32 or F16 or BF16), on the matrices NativeDense uploads and only where the GGUF stores them as Q8_0.
// NativeDense::load asks for each matrix's bytes: W + s B A (s = scale * alpha / rank; alpha 0: s = scale), rounded to
// Q8_0 again as ggml does.  From there on nothing in the engine knows about the adapter: same kernels, same speed, same
// memory.  It is on for the whole run; the base GGUF is never written.
//
// Host code only (no device), so dense_adapter_test checks it without a card.
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace strata::core {

class DenseAdapter {
public:
    /// Reads the files and stacks them in order, each with its scale.  False + err on anything it would have to skip.
    bool load(const std::vector<std::pair<std::string, float>>& files, std::string& err);
    bool empty() const { return slots_.empty(); }
    size_t tensor_count() const { return slots_.size(); }
    bool covers(const std::string& name) const { return slots_.count(name) != 0; }
    /// The names it changes, sorted.
    std::vector<std::string> names() const;
    /// The Q8_0 bytes of matrix `name` (n_out rows of n_in values, from `q8`) with the adapter added.
    bool merge(const std::string& name, uint32_t type, int64_t n_in, int64_t n_out, const void* q8,
               std::vector<uint8_t>& out, std::string& err) const;
    /// Names, shapes and values with the scales applied: what a saved session is bound to.
    uint64_t digest() const;

private:
    struct Slot {
        int64_t n_in = 0, n_out = 0, rank = 0;
        std::vector<float> a, b;   ///< a: rank rows of n_in; b: rank rows of n_out (B transposed), already scaled
    };
    std::map<std::string, Slot> slots_;
};

}  // namespace strata::core
