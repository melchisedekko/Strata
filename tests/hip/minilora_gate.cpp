// Dynamic minilora's keys alone, on real states against the same scores computed elsewhere: minilora_gate PARTS.bin CHECK.bin
// CHECK.bin: int32 texts; each: int32 tokens, int32 best fact, float32 its score, int32 second fact, float32 its score, float32 states [tokens, 2560].
#include <hip/hip_runtime.h>
#include "strata/kernels/minilora.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>

namespace k = strata::kernels;

int main(int argc, char** argv) {
    if (argc < 3) return 77;
    std::string err;
    if (!k::minilora_load(argv[1], 2560, 48, err)) { std::fprintf(stderr, "%s\n", err.c_str()); return 1; }
    std::ifstream p(argv[1], std::ios::binary), f(argv[2], std::ios::binary);
    char magic[8]; int32_t h[8]; float cut; int32_t wide = 0;
    p.read(magic, 8); p.read((char*) h, 32); p.read((char*) &cut, 4);
    if (magic[7] == '2') p.read((char*) &wide, 4);
    std::string text((size_t) h[7], 0); p.read(text.data(), h[7]);
    std::vector<std::string> ids;
    for (size_t a = 0; a <= text.size();) { const size_t b = std::min(text.find('\n', a), text.size()); ids.push_back(text.substr(a, b - a)); a = b + 1; }
    int32_t n = 0; f.read((char*) &n, 4);
    float worst = 0, *x = nullptr; int wrong = 0, close = 0; long long tokens = 0; double ms = 0;
    if (hipMalloc(&x, 4096ull * 2560 * 4) != hipSuccess) return 2;
    for (int i = 0; i < n; ++i) {
        struct { int32_t T, who; float s; int32_t who2; float s2; } r;
        f.read((char*) &r, sizeof r);
        std::vector<float> v((size_t) r.T * 2560);
        f.read((char*) v.data(), (std::streamsize) (v.size() * 4));
        if (!f || r.T > 4096 || hipMemcpy(x, v.data(), v.size() * 4, hipMemcpyHostToDevice) != hipSuccess) return 2;
        k::minilora_begin(r.T, true);
        const auto t = std::chrono::steady_clock::now();
        k::minilora_gate(x, r.T, nullptr, 0, 0, nullptr);
        hipDeviceSynchronize();
        if (i) { ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t).count(); tokens += r.T; }
        float s; long long rows;
        const std::string open = k::minilora_report(s, rows);
        worst = std::max(worst, std::fabs(s - r.s));
        const std::string want = r.s > cut ? ids[(size_t) r.who] : "";
        if (open != want) { if (r.s - r.s2 < 1e-3f || std::fabs(r.s - cut) < 1e-3f) ++close; else ++wrong; }
    }
    std::printf("%d texts, %d numbers a key: largest score difference %.5f, other opening %d (and %d within 0.001), %.1f us a token\n", n, 2560 + wide, worst, wrong, close, 1000 * ms / tokens);
    return wrong || worst > 2e-3f;
}
