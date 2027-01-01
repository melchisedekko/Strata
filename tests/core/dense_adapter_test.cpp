// tests/core/dense_adapter_test.cpp - the LoRA merge of dense_adapter.hpp, on the host.
//   dense_adapter_test                                   synthetic files
//   dense_adapter_test --compare BASE.gguf ADAPTER REF.gguf   real models (any shard): merged BASE against REF
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>

#include "strata/artifact/gguf_reader.hpp"
#include "strata/artifact/gguf_split.hpp"
#include "strata/core/dense_adapter.hpp"

using strata::core::DenseAdapter;
namespace {
int g_fail = 0;
void check(bool ok, const char* what) { std::printf("  %s %s\n", ok ? "ok  " : "FAIL", what); g_fail += !ok; }

struct T { std::string name; std::vector<uint64_t> ne; std::vector<float> v; };
std::string write(const std::string& file, const std::vector<T>& ts, float alpha, const std::string& type = "adapter") {
    const auto path = (std::filesystem::temp_directory_path() / file).string();
    std::string b = "GGUF";
    auto raw = [&](const auto& x) { b.append((const char*) &x, sizeof x); };
    auto str = [&](const std::string& s) { raw((uint64_t) s.size()); b += s; };
    raw((uint32_t) 3); raw((uint64_t) ts.size()); raw((uint64_t) 3);
    str("general.type"); raw((uint32_t) 8); str(type);
    str("adapter.type"); raw((uint32_t) 8); str("lora");
    str("adapter.lora.alpha"); raw((uint32_t) 6); raw(alpha);
    uint64_t off = 0;
    for (const auto& t : ts) {
        str(t.name); raw((uint32_t) t.ne.size());
        for (uint64_t n : t.ne) raw(n);
        raw((uint32_t) 0); raw(off);
        off += (t.v.size() * 4 + 31) / 32 * 32;
    }
    b.resize((b.size() + 31) / 32 * 32);
    for (const auto& t : ts) { b.append((const char*) t.v.data(), t.v.size() * 4); b.resize((b.size() + 31) / 32 * 32); }
    std::ofstream(path, std::ios::binary).write(b.data(), (std::streamsize) b.size());
    return path;
}
float step_of(const uint8_t* p) {   // normal halves only: enough for the values used here
    uint16_t h; std::memcpy(&h, p, 2);
    if (h == 0) return 0.0f;
    if ((h >> 10) == 0) return (float) h * 0x1p-24f;
    return std::ldexp(1.0f + (float) (h & 1023) / 1024.0f, (h >> 10) - 15);
}
std::vector<float> values(const uint8_t* q, size_t n) {
    std::vector<float> v(n);
    for (size_t i = 0; i < n; ++i) v[i] = step_of(q + i / 32 * 34) * (float) (int8_t) q[i / 32 * 34 + 2 + i % 32];
    return v;
}

int compare(const char* base, const char* adapter, const char* ref) {
    DenseAdapter ad; std::string err;
    if (!ad.load({{adapter, 1.0f}}, err)) { std::printf("%s\n", err.c_str()); return 1; }
    std::map<std::string, std::pair<const strata::TensorInfo*, const strata::GgufFile*>> in_ref;
    std::vector<std::unique_ptr<strata::GgufFile>> files;
    for (const auto& p : strata::gguf_split_paths(ref)) {
        files.push_back(std::make_unique<strata::GgufFile>(p));
        for (const auto& t : files.back()->tensors()) in_ref[t.name] = {&t, files.back().get()};
    }
    size_t seen = 0; double worst = 0, sum = 0, edit = 0, most_step = 0;
    for (const auto& p : strata::gguf_split_paths(base)) {
        strata::GgufFile f(p);
        for (const auto& t : f.tensors()) {
            if (!ad.covers(t.name)) continue;
            std::vector<uint8_t> out;
            if (!ad.merge(t.name, t.type, (int64_t) t.shape[0], (int64_t) t.shape[1], f.tensor_data(t), out, err)) {
                std::printf("%s\n", err.c_str()); return 1;
            }
            const size_t n = (size_t) t.elements();
            const auto w = values((const uint8_t*) f.tensor_data(t), n), m = values(out.data(), n);
            const auto* q = (const uint8_t*) in_ref.at(t.name).second->tensor_data(*in_ref.at(t.name).first);
            const auto r = values(q, n);
            double dr = 0, dw = 0, ww = 0;
            for (size_t i = 0; i < n; ++i) {
                dr += (double) (m[i] - r[i]) * (m[i] - r[i]); dw += (double) (r[i] - w[i]) * (r[i] - w[i]); ww += (double) w[i] * w[i];
                const float st = step_of(q + i / 32 * 34);
                if (st > 0) most_step = std::max(most_step, (double) std::fabs(m[i] - r[i]) / st);
            }
            worst = std::max(worst, std::sqrt(dr / ww)); sum += std::sqrt(dr / ww); edit += std::sqrt(dw / ww);
            ++seen;
        }
    }
    std::printf("%zu of %zu matrices; against the reference: mean %.4f, most %.4f of the weights (the edit itself %.4f); "
                "largest difference of one value %.2f Q8_0 steps\n", seen, ad.tensor_count(), sum / seen, worst, edit / seen, most_step);
    return seen == ad.tensor_count() ? 0 : 1;
}
}  // namespace

int main(int argc, char** argv) {
    if (argc == 5 && std::strcmp(argv[1], "--compare") == 0) return compare(argv[2], argv[3], argv[4]);
    std::printf("dense_adapter_test\n");
    const int64_t n_in = 64, n_out = 6;
    std::vector<float> w((size_t) (n_in * n_out));
    std::vector<uint8_t> q((size_t) (n_in / 32 * 34 * n_out));
    for (size_t b = 0; b < q.size() / 34; ++b) {
        const uint16_t h = (uint16_t) ((8 + b % 3) << 10);   // steps 2^-7 .. 2^-5
        std::memcpy(&q[b * 34], &h, 2);
        for (int j = 0; j < 32; ++j) q[b * 34 + 2 + j] = (uint8_t) (int8_t) (j == 0 ? 127 : (int) ((b * 37 + j * 29) % 255) - 127);
    }
    w = values(q.data(), w.size());
    std::vector<float> a((size_t) (2 * n_in)), bt((size_t) (2 * n_out));
    for (size_t i = 0; i < a.size(); ++i) a[i] = std::sin(0.7f * (float) i) * 0.2f;
    for (size_t i = 0; i < bt.size(); ++i) bt[i] = i / 2 == 3 ? 0.0f : std::cos(1.3f * (float) i);   // row 3 is left alone
    const std::string name = "blk.4.ssm_out.weight";
    const T la{name + ".lora_a", {(uint64_t) n_in, 2}, a}, lb{name + ".lora_b", {2, (uint64_t) n_out}, bt};
    const auto path = write("strata_adapter.gguf", {la, lb}, 4.0f);   // alpha 4, rank 2: twice B A
    DenseAdapter ad; std::string err; std::vector<uint8_t> out;
    check(ad.load({{path, 0.5f}}, err) && ad.tensor_count() == 1 && ad.covers(name), "loads");
    check(ad.merge(name, 8, n_in, n_out, q.data(), out, err), "merges");
    const auto m = values(out.data(), w.size());
    bool close = true;
    for (int64_t o = 0; o < n_out; ++o)
        for (int64_t i = 0; i < n_in; ++i) {
            const size_t k = (size_t) (o * n_in + i);
            const float want = w[k] + a[(size_t) i] * bt[(size_t) (o * 2)] + a[(size_t) (n_in + i)] * bt[(size_t) (o * 2 + 1)];
            close &= std::fabs(m[k] - want) <= 0.501f * step_of(&out[k / 32 * 34]) + 1e-3f * std::fabs(want);
        }
    check(close, "W + scale alpha / rank B A, within half a step");
    check(std::memcmp(&out[3 * 68], &q[3 * 68], 68) == 0 && std::memcmp(out.data(), q.data(), 68) != 0, "an untouched row keeps its bytes");
    DenseAdapter zero, twice, one;
    check(zero.load({{path, 0.0f}}, err) && zero.merge(name, 8, n_in, n_out, q.data(), out, err) && out == q, "scale 0 changes nothing");
    std::vector<uint8_t> x, y;
    check(twice.load({{path, 0.25f}, {path, 0.25f}}, err) && twice.merge(name, 8, n_in, n_out, q.data(), x, err) &&
          ad.merge(name, 8, n_in, n_out, q.data(), y, err), "two files stack");
    const auto vx = values(x.data(), w.size()), vy = values(y.data(), w.size());
    bool same = true;
    for (size_t i = 0; i < vx.size(); ++i) same &= std::fabs(vx[i] - vy[i]) <= 1.01f * step_of(&y[i / 32 * 34]);
    check(same, "two halves are the whole");
    check(one.load({{path, 1.0f}}, err) && one.digest() != ad.digest() && ad.digest() != zero.digest(), "the digest follows the scale");
    check(!ad.merge(name, 30, n_in, n_out, q.data(), out, err), "refuses a matrix that is not Q8_0");
    check(!ad.merge(name, 8, n_in, n_out + 1, q.data(), out, err), "refuses other dimensions");
    check(!ad.load({{write("strata_adapter_half.gguf", {la}, 1.0f), 1.0f}}, err), "refuses lora_a without lora_b");
    check(!ad.load({{write("strata_adapter_model.gguf", {la, lb}, 1.0f, "model"), 1.0f}}, err), "refuses a model file");
    check(!ad.load({{write("strata_adapter_other.gguf", {la, lb, T{"output.weight", {2}, {1, 2}}}, 1.0f), 1.0f}}, err), "refuses other tensors");
    for (const char* f : {"strata_adapter.gguf", "strata_adapter_half.gguf", "strata_adapter_model.gguf", "strata_adapter_other.gguf"})
        std::filesystem::remove(std::filesystem::temp_directory_path() / f);
    std::printf(g_fail ? "dense_adapter_test: %d FAILED\n" : "dense_adapter_test: all passed\n", g_fail);
    return g_fail != 0;
}
