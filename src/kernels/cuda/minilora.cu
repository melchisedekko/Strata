// src/kernels/cuda/minilora.cu - see include/strata/kernels/minilora.hpp.
#include "strata/kernels/minilora.hpp"

#include <cuda_runtime.h>

#include <cstdio>
#include <cstring>
#include <memory>
#include <stdexcept>

namespace strata::kernels {
namespace {

constexpr int THREADS = 256;
constexpr int kMaxRank = 16;

struct State {                      // on the device; written by the host only between requests
    unsigned long long best;        // the ordered bits of the highest score << 32 | its fact; 0 = nothing scored
    unsigned long long rows;        // layer `first` rows a part was applied to
    int prompt;                     // the prompt's length
    int on;
};

MiniloraInfo g_info;
State* g_state = nullptr;
float* g_w = nullptr;               // [facts, n_embd]
float* g_b = nullptr;               // [facts]
int* g_has = nullptr;               // [facts]: 1 = the fact has parts
uint16_t *g_A = nullptr, *g_B = nullptr;   // fp16: [facts, layers, rank, n_in], [facts, layers, rank, n_embd]
float g_cut = 0.0f;
std::vector<std::string> g_ids;

// fp16 -> fp32 by bits (normal, subnormal and zero; the file has no inf or nan)
__device__ __forceinline__ float half_(uint16_t h) {
    const uint32_t s = (uint32_t) (h & 0x8000u) << 16, m = h & 0x7fffu;
    if (m < 0x0400u) {
        const float v = (float) m * 5.9604644775390625e-08f;   // 2^-24
        return s ? -v : v;
    }
    union { uint32_t u; float f; } c;
    c.u = s | ((m << 13) + 0x38000000u);
    return c.f;
}
__host__ __device__ __forceinline__ unsigned int ordered_(float v) {   // the order of floats as the order of unsigned ints
    union { float f; unsigned int u; } c;
    c.f = v;
    return (c.u & 0x80000000u) ? ~c.u : (c.u | 0x80000000u);
}
__host__ __device__ __forceinline__ float unordered_(unsigned int u) {
    union { float f; unsigned int u; } c;
    c.u = (u & 0x80000000u) ? (u & 0x7fffffffu) : ~u;
    return c.f;
}

// one block per (token, fact)
__global__ void gate_kernel(const float* __restrict__ x, const float* __restrict__ w, const float* __restrict__ b, State* st, int n,
                            const int32_t* __restrict__ pos, int stride, long long p0) {
    const int t = blockIdx.x, f = blockIdx.y;
    const long long p = pos != nullptr ? (long long) pos[(int64_t) t * stride] : p0 + t;
    if (!st->on || p >= st->prompt) return;
    __shared__ float sd[THREADS], sn[THREADS];
    const float *xr = x + (int64_t) t * n, *wr = w + (int64_t) f * n;
    float d = 0.0f, q = 0.0f;
    for (int i = threadIdx.x; i < n; i += THREADS) {
        const float v = xr[i];
        d = fmaf(v, wr[i], d);
        q = fmaf(v, v, q);
    }
    sd[threadIdx.x] = d;
    sn[threadIdx.x] = q;
    __syncthreads();
    if (threadIdx.x == 0) {
        for (int i = 1; i < THREADS; ++i) { d += sd[i]; q += sn[i]; }
        const float s = d / fmaxf(sqrtf(q), 1e-12f) + b[f];
        atomicMax(&st->best, ((unsigned long long) ordered_(s) << 32) | (unsigned int) f);
    }
}

// one block per token
template <bool HALF>
__global__ void apply_kernel(const void* __restrict__ k, int64_t ldk, float* __restrict__ y, const uint16_t* __restrict__ A,
                             const uint16_t* __restrict__ B, const int* __restrict__ has, State* st, float cut, int layer, int n_layers,
                             int rank, int n_in, int n, const int32_t* __restrict__ pos, int stride, long long p0) {
    const int t = blockIdx.x;
    const long long p = pos != nullptr ? (long long) pos[(int64_t) t * stride] : p0 + t;
    if (!st->on || p < st->prompt - 1 || st->best == 0) return;
    if (!(unordered_((unsigned int) (st->best >> 32)) > cut)) return;
    const int f = (int) (st->best & 0xffffffffu);
    if (!has[f]) return;
    __shared__ float part[THREADS], a[kMaxRank];
    const uint16_t* Af = A + ((int64_t) f * n_layers + layer) * rank * n_in;
    const uint16_t* Bf = B + ((int64_t) f * n_layers + layer) * rank * n;
    for (int r = 0; r < rank; ++r) {
        float d = 0.0f;
        for (int i = threadIdx.x; i < n_in; i += THREADS) {
            const float v = HALF ? half_(((const uint16_t*) k)[(int64_t) t * ldk + i]) : ((const float*) k)[(int64_t) t * ldk + i];
            d = fmaf(v, half_(Af[(int64_t) r * n_in + i]), d);
        }
        part[threadIdx.x] = d;
        __syncthreads();
        if (threadIdx.x == 0) {
            for (int i = 1; i < THREADS; ++i) d += part[i];
            a[r] = d;
        }
        __syncthreads();
    }
    for (int i = threadIdx.x; i < n; i += THREADS) {
        float d = 0.0f;
        for (int r = 0; r < rank; ++r) d = fmaf(half_(Bf[(int64_t) r * n + i]), a[r], d);
        y[(int64_t) t * n + i] += d;
    }
    if (threadIdx.x == 0 && layer == 0) atomicAdd(&st->rows, 1ull);
}

void check(const char* what) {
    const cudaError_t e = cudaGetLastError();
    if (e != cudaSuccess) throw std::runtime_error(std::string(what) + ": " + cudaGetErrorString(e));
}

struct Close { void operator()(std::FILE* f) const { if (f) std::fclose(f); } };

template <class T>
bool upload(std::FILE* f, T*& dst, size_t n) {
    std::vector<T> h(n);
    return std::fread(h.data(), sizeof(T), n, f) == n && cudaMalloc(&dst, n * sizeof(T)) == cudaSuccess &&
           cudaMemcpy(dst, h.data(), n * sizeof(T), cudaMemcpyHostToDevice) == cudaSuccess;
}

}  // namespace

const MiniloraInfo& minilora() { return g_info; }

bool minilora_load(const std::string& path, int64_t n_embd, int64_t n_layers, std::string& err) {
    std::unique_ptr<std::FILE, Close> f(std::fopen(path.c_str(), "rb"));
    char magic[8] = {};
    int32_t h[8] = {};   // gate layer, first layer, layers, rank, facts, n_embd, n_in, bytes of the ids
    if (!f || std::fread(magic, 1, 8, f.get()) != 8 || std::memcmp(magic, "MINILOR1", 8) != 0 || std::fread(h, 4, 8, f.get()) != 8 ||
        std::fread(&g_cut, 4, 1, f.get()) != 1) { err = "minilora: " + path + " is not a parts file"; return false; }
    if (h[5] != n_embd || h[4] < 1 || h[4] > 1000000 || h[3] < 1 || h[3] > kMaxRank || h[2] < 1 || h[1] <= h[0] || h[0] < 0 ||
        h[1] + h[2] > n_layers || h[6] < 1 || h[6] > 65536 || h[7] < 0 || h[7] > (1 << 28)) { err = "minilora: " + path + " does not fit this model"; return false; }
    std::string ids((size_t) h[7], '\0');
    if (std::fread(ids.data(), 1, ids.size(), f.get()) != ids.size()) { err = "minilora: short file"; return false; }
    g_ids.clear();
    for (size_t a = 0, b; a < ids.size(); a = b + 1) {
        b = ids.find('\n', a);
        if (b == std::string::npos) b = ids.size();
        g_ids.push_back(ids.substr(a, b - a));
    }
    const size_t F = (size_t) h[4], N = (size_t) h[5], cells = F * (size_t) h[2] * (size_t) h[3];
    if (g_ids.size() != F) { err = "minilora: the ids do not match the facts"; return false; }
    if (!upload(f.get(), g_w, F * N) || !upload(f.get(), g_b, F) || !upload(f.get(), g_has, F) || !upload(f.get(), g_A, cells * (size_t) h[6]) ||
        !upload(f.get(), g_B, cells * N) || cudaMalloc(&g_state, sizeof(State)) != cudaSuccess) {
        err = "minilora: a short file, or no room on the device";
        return false;
    }
    g_info.gate_layer = h[0]; g_info.first = h[1]; g_info.n_layers = h[2]; g_info.rank = h[3]; g_info.n_facts = h[4];
    g_info.n_embd = h[5]; g_info.n_in = h[6]; g_info.loaded = true;
    minilora_begin(0, false);
    std::fprintf(stderr, "strata: minilora: %d facts, rank %d, layers %d-%d, key at layer %d, cut %.4f, %.0f MiB on the device\n", h[4], h[3],
                 h[1], h[1] + h[2] - 1, h[0], g_cut, (double) (cells * ((size_t) h[6] + N) * 2 + F * N * 4) / 1048576.0);
    return true;
}

void minilora_begin(int64_t n_prompt, bool on) {
    if (!g_info.loaded) return;
    const State s{0, 0, (int) n_prompt, on ? 1 : 0};
    if (cudaDeviceSynchronize() != cudaSuccess || cudaMemcpy(g_state, &s, sizeof s, cudaMemcpyHostToDevice) != cudaSuccess)
        throw std::runtime_error("minilora: the request's state could not be set");
}

std::string minilora_report(float& score, long long& rows) {
    State s{};
    score = 0.0f; rows = 0;
    if (!g_info.loaded || cudaDeviceSynchronize() != cudaSuccess || cudaMemcpy(&s, g_state, sizeof s, cudaMemcpyDeviceToHost) != cudaSuccess || s.best == 0) return "";
    score = unordered_((unsigned int) (s.best >> 32));
    rows = (long long) s.rows;
    return score > g_cut ? g_ids[(size_t) (s.best & 0xffffffffu)] : "";
}

void minilora_gate(const float* x, int64_t T, const int32_t* pos, int pos_stride, int64_t p0, void* stream) {
    gate_kernel<<<dim3((unsigned) T, (unsigned) g_info.n_facts), THREADS, 0, (cudaStream_t) stream>>>(x, g_w, g_b, g_state, (int) g_info.n_embd, pos,
                                                                                                      pos_stride, (long long) p0);
    check("minilora_gate");
}

void minilora_apply(int64_t layer, const float* k, const uint16_t* k_half, int64_t ldk, float* y, int64_t T, const int32_t* pos,
                    int pos_stride, int64_t p0, void* stream) {
    const int l = (int) layer - g_info.first;
    if (k_half != nullptr)
        apply_kernel<true><<<(unsigned) T, THREADS, 0, (cudaStream_t) stream>>>(k_half, ldk, y, g_A, g_B, g_has, g_state, g_cut, l, g_info.n_layers,
                                                                                g_info.rank, (int) g_info.n_in, (int) g_info.n_embd, pos, pos_stride, (long long) p0);
    else
        apply_kernel<false><<<(unsigned) T, THREADS, 0, (cudaStream_t) stream>>>(k, ldk, y, g_A, g_B, g_has, g_state, g_cut, l, g_info.n_layers,
                                                                                 g_info.rank, (int) g_info.n_in, (int) g_info.n_embd, pos, pos_stride, (long long) p0);
    check("minilora_apply");
}

}  // namespace strata::kernels
