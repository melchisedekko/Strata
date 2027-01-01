// src/core/dense_adapter.cpp - see dense_adapter.hpp.
#include "strata/core/dense_adapter.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <exception>
#include <thread>

#include "strata/artifact/gguf_reader.hpp"

namespace strata::core {
namespace {

constexpr uint32_t F32 = 0, F16 = 1, Q8_0 = 8, BF16 = 30;
constexpr int64_t MAX_RANK = 512;

float from_half(uint16_t h) {
    const uint32_t sign = (uint32_t) (h & 0x8000u) << 16, e = (h >> 10) & 31u, m = h & 0x3ffu;
    uint32_t x;
    if (e == 0) {
        const float f = (float) m * 0x1p-24f;
        std::memcpy(&x, &f, 4);
        x |= sign;
    } else {
        x = sign | (e == 31 ? 0x7f800000u : (e + 112) << 23) | (m << 13);
    }
    float f;
    std::memcpy(&f, &x, 4);
    return f;
}

uint16_t to_half(float f) {   // f >= 0 and finite (a block's step); ties to even, as the F16C the GGUFs were made with
    uint32_t x;
    std::memcpy(&x, &f, 4);
    const int32_t e = (int32_t) (x >> 23) - 112;
    uint32_t m = x & 0x7fffffu;
    if (e >= 31) return 0x7c00u;
    uint32_t shift = 13, h;
    if (e <= 0) {
        if (e < -10) return 0;
        m |= 0x800000u;
        shift = (uint32_t) (14 - e);
        h = m >> shift;
    } else {
        h = ((uint32_t) e << 10) | (m >> 13);
    }
    const uint32_t rem = m & ((1u << shift) - 1), half = 1u << (shift - 1);
    if (rem > half || (rem == half && (h & 1u))) ++h;
    return (uint16_t) h;
}

bool floats(const strata::GgufFile& f, const strata::TensorInfo& t, std::vector<float>& out) {
    const uint64_t n = t.elements(), size = t.type == F32 ? 4 : 2;
    if (t.type != F32 && t.type != F16 && t.type != BF16) return false;
    const uint64_t payload = f.file_size() - f.data_start();
    if (n == 0 || n > payload / size || t.offset > payload - n * size) return false;
    const auto* p = (const uint8_t*) f.tensor_data(t);
    out.resize((size_t) n);
    if (t.type == F32) {
        std::memcpy(out.data(), p, (size_t) n * 4);
    } else {
        for (uint64_t i = 0; i < n; ++i) {
            uint16_t h;
            std::memcpy(&h, p + i * 2, 2);
            if (t.type == F16) {
                out[i] = from_half(h);
            } else {
                const uint32_t x = (uint32_t) h << 16;
                std::memcpy(&out[i], &x, 4);
            }
        }
    }
    return std::all_of(out.begin(), out.end(), [](float v) { return std::isfinite(v); });
}

}  // namespace

bool DenseAdapter::load(const std::vector<std::pair<std::string, float>>& files, std::string& err) {
    std::map<std::string, Slot> slots;
    try {
        for (const auto& [path, scale] : files) {
            strata::GgufFile f(path);
            const auto *type = f.get("general.type"), *kind = f.get("adapter.type"), *alpha = f.get("adapter.lora.alpha");
            if (type == nullptr || type->s != "adapter" || kind == nullptr || kind->s != "lora") {
                err = path + ": not a LoRA adapter GGUF (general.type adapter, adapter.type lora)";
                return false;
            }
            if (!std::isfinite(scale) || (alpha != nullptr && (!alpha->is_num() || !std::isfinite(alpha->num())))) {
                err = path + ": the scale and adapter.lora.alpha must be finite numbers";
                return false;
            }
            std::map<std::string, std::pair<const strata::TensorInfo*, const strata::TensorInfo*>> pairs;
            for (const auto& t : f.tensors()) {
                const bool a = t.name.ends_with(".lora_a"), b = t.name.ends_with(".lora_b");
                if (!a && !b) { err = path + ": " + t.name + " is neither a lora_a nor a lora_b tensor"; return false; }
                auto& slot = pairs[t.name.substr(0, t.name.size() - 7)];
                (a ? slot.first : slot.second) = &t;
            }
            if (pairs.empty()) { err = path + ": no lora_a / lora_b tensors"; return false; }
            for (const auto& [name, pair] : pairs) {
                const auto *a = pair.first, *b = pair.second;
                if (a == nullptr || b == nullptr) { err = path + ": " + name + " lacks lora_a or lora_b"; return false; }
                // llama.cpp's shapes: lora_a ne = [n_in, rank], lora_b ne = [rank, n_out] (a trailing 1 may be dropped)
                const auto ne = [](const strata::TensorInfo& t, size_t i) { return i < t.shape.size() ? (int64_t) t.shape[i] : 1; };
                const int64_t n_in = ne(*a, 0), rank = ne(*a, 1), n_out = ne(*b, 1);
                if (a->shape.size() > 2 || b->shape.size() > 2 || ne(*b, 0) != rank || rank < 1 || rank > MAX_RANK) {
                    err = path + ": " + name + ": lora_a must be [n_in, r] and lora_b [r, n_out], r at most " +
                          std::to_string(MAX_RANK);
                    return false;
                }
                std::vector<float> va, vb;
                if (!floats(f, *a, va) || !floats(f, *b, vb)) {
                    err = path + ": " + name + ": the values must be finite F32, F16 or BF16, all in the file";
                    return false;
                }
                Slot& s = slots[name];
                if (s.rank != 0 && (s.n_in != n_in || s.n_out != n_out)) {
                    err = path + ": " + name + ": another adapter has this matrix with other dimensions";
                    return false;
                }
                const float k = scale * (alpha != nullptr && alpha->num() != 0.0 ? (float) alpha->num() / (float) rank : 1.0f);
                s.n_in = n_in;
                s.n_out = n_out;
                s.a.insert(s.a.end(), va.begin(), va.end());
                for (int64_t r = 0; r < rank; ++r)
                    for (int64_t o = 0; o < n_out; ++o) s.b.push_back(k * vb[(size_t) (o * rank + r)]);
                s.rank += rank;
            }
        }
    } catch (const std::exception& e) {
        err = e.what();
        return false;
    }
    slots_ = std::move(slots);
    return true;
}

std::vector<std::string> DenseAdapter::names() const {
    std::vector<std::string> out;
    for (const auto& [name, slot] : slots_) out.push_back(name);
    return out;
}

bool DenseAdapter::merge(const std::string& name, uint32_t type, int64_t n_in, int64_t n_out, const void* q8,
                         std::vector<uint8_t>& out, std::string& err) const {
    const auto it = slots_.find(name);
    if (it == slots_.end()) { err = "no adapter for " + name; return false; }
    const Slot& s = it->second;
    if (type != Q8_0) { err = name + " is not Q8_0 in this GGUF: the adapter cannot be merged into it"; return false; }
    if (s.n_in != n_in || s.n_out != n_out || n_in % 32 != 0) {
        err = name + " is " + std::to_string(n_in) + " x " + std::to_string(n_out) + ", the adapter " +
              std::to_string(s.n_in) + " x " + std::to_string(s.n_out);
        return false;
    }
    const size_t row = (size_t) (n_in / 32 * 34);
    out.resize(row * (size_t) n_out);
    auto work = [&](int64_t lo, int64_t hi) {
        std::vector<float> d((size_t) n_in);
        for (int64_t o = lo; o < hi; ++o) {
            std::fill(d.begin(), d.end(), 0.0f);
            for (int64_t r = 0; r < s.rank; ++r) {
                const float b = s.b[(size_t) (r * n_out + o)];
                const float* a = s.a.data() + r * n_in;
                for (int64_t i = 0; i < n_in; ++i) d[(size_t) i] += b * a[i];
            }
            const uint8_t* src = (const uint8_t*) q8 + (size_t) o * row;
            uint8_t* dst = out.data() + (size_t) o * row;
            // a row the adapter leaves alone keeps its bytes (scale 0, or a B of zeros)
            if (std::all_of(d.begin(), d.end(), [](float v) { return v == 0.0f; })) { std::memcpy(dst, src, row); continue; }
            for (int64_t k = 0; k < n_in / 32; ++k, src += 34, dst += 34) {
                uint16_t h;
                std::memcpy(&h, src, 2);
                const float step = from_half(h);
                float v[32], top = 0.0f;
                for (int j = 0; j < 32; ++j) {
                    v[j] = step * (float) (int8_t) src[2 + j] + d[(size_t) (k * 32 + j)];
                    top = (std::max)(top, std::fabs(v[j]));
                }
                const float now = top / 127.0f, inv = now != 0.0f ? 1.0f / now : 0.0f;
                const uint16_t hn = to_half(now);
                std::memcpy(dst, &hn, 2);
                for (int j = 0; j < 32; ++j) dst[2 + j] = (uint8_t) (int8_t) std::lround(v[j] * inv);
            }
        }
    };
    const int64_t nt = (std::min<int64_t>)(4, (std::max)(1u, std::thread::hardware_concurrency()));
    std::vector<std::thread> pool;
    for (int64_t i = 0; i < nt; ++i) pool.emplace_back(work, n_out * i / nt, n_out * (i + 1) / nt);
    for (auto& t : pool) t.join();
    return true;
}

uint64_t DenseAdapter::digest() const {
    uint64_t h = 1469598103934665603ull;   // FNV-1a
    auto add = [&](const void* p, size_t n) {
        for (size_t i = 0; i < n; ++i) h = (h ^ ((const uint8_t*) p)[i]) * 1099511628211ull;
    };
    for (const auto& [name, s] : slots_) {
        add(name.c_str(), name.size() + 1);
        add(&s.n_in, 8); add(&s.n_out, 8); add(&s.rank, 8);
        add(s.a.data(), s.a.size() * 4); add(s.b.data(), s.b.size() * 4);
    }
    return h;
}

}  // namespace strata::core
