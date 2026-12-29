// src/kernels/cuda/minilora.cu - see include/strata/kernels/minilora.hpp.
#include "strata/kernels/minilora.hpp"

#include <cuda_runtime.h>
#ifdef STRATA_USE_HIP
#include <hipblas/hipblas.h>
#endif

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <stdexcept>

namespace strata::kernels {
namespace {

constexpr int THREADS = 256;
constexpr int kMaxRank = 16;
constexpr int kMaxOpen = 8;
constexpr int kPending = 16;          // rows of a window (kVerifyMaxT is 12)
constexpr int kWideRows = 64;         // rows widened together (wide keys)
constexpr int kPromptRows = 256;      // the same while a prompt is read in chunks: matrix products (HIP)
constexpr int kMaxEmbd = 4096;        // a row of R in shared memory

enum { kSum, kScale, kCap, kPick, kShare, kLead, kKey };   // as they are; times `scale`; the sum no longer than the longest part; the longest alone; each by its share of the squared lengths; the longest at the first layer, alone in every layer of that token; the one whose key scores highest on that token (along=1), the same

constexpr int kLeads = 256;

struct State {                      // on the device; written by the host only between requests
    unsigned long long best;        // the ordered bits of the highest score << 32 | its fact; 0 = nothing scored
    int open[kMaxOpen];             // the facts whose parts act, -1 = none; filled in the order they opened
    int most;                       // how many may be open
    float next;                     // the cut for a further fact once one is over the main cut, while the prompt is read; 0 = the main cut
    int along;                      // 1 = the keys go on reading along the reply; 0 = the prompt alone decides
    int replying;                   // 1 = the keys have read a token of the reply
    int pending[kPending];          // the last window's reply rows: their positions, -1 = none
    int mix;                        // how two or more open parts act on a token: kSum...
    float scale;                    // kScale: each part times this
    int told;                       // 1 = `open` was given with the request (tests): the keys only report
    unsigned long long rows;        // layer `first` rows a part was applied to
    unsigned long long won[kMaxOpen];   // kPick, two or more open: how many times (tokens x layers) each part was the one that acted
    int lead[kLeads];               // kLead: the slot chosen at the first layer, by position (a window is far shorter than this)
    int prompt;                     // the prompt's length
    int on;
};

MiniloraInfo g_info;
State* g_state = nullptr;
float* g_w = nullptr;               // [facts, n_embd + wide]
float* g_b = nullptr;               // [facts]
unsigned int* g_pend = nullptr;     // [kPending, facts]: the last window's reply scores, not counted until its tokens are kept
unsigned int* g_top = nullptr;      // [facts]: the ordered bits of each fact's highest score so far
int* g_has = nullptr;               // [facts]: 1 = the fact has parts
uint16_t *g_A = nullptr, *g_B = nullptr;   // fp16: [facts, layers, rank, n_in], [facts, layers, rank, n_embd]
float* g_R = nullptr;               // [wide, n_embd], wide keys only: the same for every fact (fp16 in the file)
float* g_v = nullptr;               // [kPromptRows, n_embd + wide]
float* g_s = nullptr;               // [kPromptRows, facts]: products with the keys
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

// wide keys: v = [x, relu(R x)] for up to kWideRows tokens.  One block per row of R, one thread per token, so R is read once for all of them.
__global__ void widen_kernel(const float* __restrict__ x, const float* __restrict__ R, float* __restrict__ v, const State* st, int T, int n, int wide,
                             const int32_t* __restrict__ pos, int stride, long long p0) {
    __shared__ float row[kMaxEmbd];
    const int j = blockIdx.x, t = threadIdx.x;
    const long long first = pos != nullptr ? (long long) pos[0] : p0;
    if (!st->on || (first >= st->prompt && !st->along)) return;   // nothing in these rows is scored
    for (int i = t; i < n; i += kWideRows) row[i] = R[(int64_t) j * n + i];
    __syncthreads();
    if (t >= T) return;
    const float* xr = x + (int64_t) t * n;
    float* vr = v + (int64_t) t * (n + wide);
    float d = 0.0f;
    for (int i = 0; i < n; ++i) d = fmaf(xr[i], row[i], d);
    vr[n + j] = fmaxf(d, 0.0f);
    for (int i = j; i < n; i += wide) vr[i] = xr[i];
}

__global__ void to_float_kernel(const uint16_t* __restrict__ a, float* __restrict__ b, int64_t n) {
    for (int64_t i = (int64_t) blockIdx.x * THREADS + threadIdx.x; i < n; i += (int64_t) gridDim.x * THREADS) b[i] = half_(a[i]);
}

// prompt chunks, one block per token: v's second part holds R x; x goes in front and the negative ones to zero
__global__ void rectify_kernel(const float* __restrict__ x, float* __restrict__ v, int n, int wide) {
    float* vr = v + (int64_t) blockIdx.x * (n + wide);
    const float* xr = x + (int64_t) blockIdx.x * n;
    for (int i = threadIdx.x; i < n + wide; i += THREADS) vr[i] = i < n ? xr[i] : fmaxf(vr[i], 0.0f);
}

// prompt chunks, one block per token: the products with the keys become scores
__global__ void score_kernel(const float* __restrict__ v, const float* __restrict__ prod, const float* __restrict__ b, State* st, unsigned int* top, int facts,
                             int width, long long p0) {
    if (!st->on || p0 + blockIdx.x >= st->prompt) return;
    __shared__ float sn[THREADS];
    const float* vr = v + (int64_t) blockIdx.x * width;
    float q = 0.0f;
    for (int i = threadIdx.x; i < width; i += THREADS) q = fmaf(vr[i], vr[i], q);
    sn[threadIdx.x] = q;
    __syncthreads();
    for (int h = THREADS / 2; h > 0; h /= 2) {
        if ((int) threadIdx.x < h) sn[threadIdx.x] += sn[threadIdx.x + h];
        __syncthreads();
    }
    const float len = fmaxf(sqrtf(sn[0]), 1e-12f);
    for (int f = threadIdx.x; f < facts; f += THREADS) {
        const unsigned int s = ordered_(prod[(int64_t) blockIdx.x * facts + f] / len + b[f]);
        atomicMax(&top[f], s);
        atomicMax(&st->best, ((unsigned long long) s << 32) | (unsigned int) f);
    }
}

// one block per (token, fact)
__global__ void gate_kernel(const float* __restrict__ x, const float* __restrict__ w, const float* __restrict__ b, State* st, unsigned int* top,
                            unsigned int* pend, int facts, int n,
                            const int32_t* __restrict__ pos, int stride, long long p0) {
    const int t = blockIdx.x, f = blockIdx.y;
    const long long p = pos != nullptr ? (long long) pos[(int64_t) t * stride] : p0 + t;
    if (!st->on || (p >= st->prompt && !st->along)) return;
    if (p >= st->prompt && t >= kPending) return;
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
        if (p >= st->prompt) {   // maybe a draft that will be thrown away: counted by commit_kernel
            pend[(int64_t) t * facts + f] = ordered_(s);
            if (f == 0) st->pending[t] = (int) p;
            return;
        }
        atomicMax(&st->best, ((unsigned long long) ordered_(s) << 32) | (unsigned int) f);
        atomicMax(&top[f], ordered_(s));
    }
}

// one thread, before the scores: a window starts where the kept tokens end, so the last window's rows before it are the model's text, the others were drafts
__global__ void commit_kernel(State* st, unsigned int* top, const unsigned int* pend, int facts, const int32_t* pos, long long p0) {
    if (!st->on || !st->along) return;
    const long long start = pos != nullptr ? (long long) pos[0] : p0;
    for (int t = 0; t < kPending; ++t) {
        if (st->pending[t] >= 0 && st->pending[t] < start) {
            st->replying = 1;
            for (int f = 0; f < facts; ++f) {
                const unsigned int v = pend[(int64_t) t * facts + f];
                if (v > top[f]) top[f] = v;
                const unsigned long long b = ((unsigned long long) v << 32) | (unsigned int) f;
                if (b > st->best) st->best = b;
            }
        }
        st->pending[t] = -1;
    }
}

// one thread, after the scores: the facts over the cut open, the strongest first; what the prompt opened stays open along the reply
__global__ void choose_kernel(State* st, const unsigned int* top, float cut, int facts) {
    if (!st->on || st->told) return;
    if (!st->replying)   // the prompt decides as a whole: a stronger fact further on takes the place
        for (int slot = 0; slot < st->most; ++slot) st->open[slot] = -1;
    const unsigned int first = ordered_(cut), further = st->next > 0.0f && !st->replying ? ordered_(st->next) : first;
    for (int slot = 0; slot < st->most; ++slot) {
        if (st->open[slot] >= 0) continue;
        const unsigned int c = slot == 0 ? first : further;
        int who = -1;
        for (int f = 0; f < facts; ++f) {
            if (top[f] <= c || (who >= 0 && top[f] <= top[who])) continue;
            bool in = false;
            for (int o = 0; o < slot; ++o) in = in || st->open[o] == f;
            if (!in) who = f;
        }
        if (who < 0) return;
        st->open[slot] = who;
    }
}

// one block per token
template <bool HALF>
__global__ void apply_kernel(const void* __restrict__ k, int64_t ldk, float* __restrict__ y, const uint16_t* __restrict__ A,
                             const uint16_t* __restrict__ B, const int* __restrict__ has, State* st, int layer, int n_layers,
                             int rank, int n_in, int n, const int32_t* __restrict__ pos, int stride, long long p0, const unsigned int* __restrict__ pend, int facts) {
    const int t = blockIdx.x;
    const long long p = pos != nullptr ? (long long) pos[(int64_t) t * stride] : p0 + t;
    if (!st->on || p < st->prompt - 1) return;
    __shared__ float part[THREADS], a[kMaxOpen][kMaxRank];
    int slots[kMaxOpen], open = 0;
    for (int slot = 0; slot < st->most; ++slot)
        if (st->open[slot] >= 0 && has[st->open[slot]]) slots[open++] = st->open[slot];
    const bool acted = open > 0;
    const auto reduce = [&](float d) {   // the threads' sum, the same number for all of them
        part[threadIdx.x] = d;
        __syncthreads();
        for (int h = THREADS / 2; h > 0; h /= 2) {
            if ((int) threadIdx.x < h) part[threadIdx.x] += part[threadIdx.x + h];
            __syncthreads();
        }
        const float all = part[0];
        __syncthreads();
        return all;
    };
    for (int o = 0; o < open; ++o) {
        const uint16_t* Af = A + ((int64_t) slots[o] * n_layers + layer) * rank * n_in;
        for (int r = 0; r < rank; ++r) {
            float d = 0.0f;
            for (int i = threadIdx.x; i < n_in; i += THREADS) {
                const float v = HALF ? half_(((const uint16_t*) k)[(int64_t) t * ldk + i]) : ((const float*) k)[(int64_t) t * ldk + i];
                d = fmaf(v, half_(Af[(int64_t) r * n_in + i]), d);
            }
            const float all = reduce(d);
            if (threadIdx.x == 0) a[o][r] = all;
            __syncthreads();
        }
    }
    const auto delta = [&](int o, int i) {
        const uint16_t* Bf = B + ((int64_t) slots[o] * n_layers + layer) * rank * n;
        float d = 0.0f;
        for (int r = 0; r < rank; ++r) d = fmaf(half_(Bf[(int64_t) r * n + i]), a[o][r], d);
        return d;
    };
    float w[kMaxOpen];
    for (int o = 0; o < open; ++o) w[o] = st->mix == kScale && open > 1 ? st->scale : 1.0f;
    if (open > 1 && st->mix >= kCap) {
        float own[kMaxOpen] = {}, sum = 0.0f, longest = 0.0f, total = 0.0f;
        for (int i = threadIdx.x; i < n; i += THREADS) {
            float y1 = 0.0f;
            for (int o = 0; o < open; ++o) { const float d = delta(o, i); own[o] = fmaf(d, d, own[o]); y1 += d; }
            sum = fmaf(y1, y1, sum);
        }
        sum = reduce(sum);
        int first = 0;
        for (int o = 0; o < open; ++o) {
            own[o] = reduce(own[o]);
            total += own[o];
            if (own[o] > longest) { longest = own[o]; first = o; }
        }
        if (st->mix == kKey && t < kPending && st->pending[t] == p)   // this window's scores, from the key layer just below
            for (int o = 0; o < open; ++o)
                if (o == 0 || pend[(int64_t) t * facts + slots[o]] > pend[(int64_t) t * facts + slots[first]]) first = o;
        if (st->mix == kLead) {   // layers run one after the other: the first one's choice is there for the rest
            if (layer > 0) first = st->lead[p % kLeads];
            else if (threadIdx.x == 0) st->lead[p % kLeads] = first;
        }
        if (threadIdx.x == 0 && (st->mix == kPick || st->mix >= kLead)) atomicAdd(&st->won[first], 1ull);
        for (int o = 0; o < open; ++o)
            w[o] = st->mix == kCap ? fminf(1.0f, sqrtf(longest / fmaxf(sum, 1e-30f))) : st->mix == kPick || st->mix >= kLead ? (o == first ? 1.0f : 0.0f) : own[o] / fmaxf(total, 1e-30f);
    }
    for (int i = threadIdx.x; i < n; i += THREADS) {
        float d = 0.0f;
        for (int o = 0; o < open; ++o) if (w[o] != 0.0f) d = fmaf(w[o], delta(o, i), d);
        if (open > 0) y[(int64_t) t * n + i] += d;
    }
    if (threadIdx.x == 0 && layer == 0 && acted) atomicAdd(&st->rows, 1ull);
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
    if (!f || std::fread(magic, 1, 8, f.get()) != 8 || (std::memcmp(magic, "MINILOR1", 8) != 0 && std::memcmp(magic, "MINILOR2", 8) != 0) || std::fread(h, 4, 8, f.get()) != 8 ||
        std::fread(&g_cut, 4, 1, f.get()) != 1) { err = "minilora: " + path + " is not a parts file"; return false; }
    if (h[5] != n_embd || h[4] < 1 || h[4] > 1000000 || h[3] < 1 || h[3] > kMaxRank || h[2] < 1 || h[1] <= h[0] || h[0] < 0 ||
        h[1] + h[2] > n_layers || h[6] < 1 || h[6] > 65536 || h[7] < 0 || h[7] > (1 << 28)) { err = "minilora: " + path + " does not fit this model"; return false; }
    int32_t wide = 0;   // MINILOR2: the key also reads relu(R x), R of this many rows at the end of the file
    if (magic[7] == '2' && (std::fread(&wide, 4, 1, f.get()) != 1 || wide < 1 || wide > (1 << 20) || n_embd > kMaxEmbd)) { err = "minilora: " + path + " does not fit this model"; return false; }
    std::string ids((size_t) h[7], '\0');
    if (std::fread(ids.data(), 1, ids.size(), f.get()) != ids.size()) { err = "minilora: short file"; return false; }
    g_ids.clear();
    for (size_t a = 0, b; a < ids.size(); a = b + 1) {
        b = ids.find('\n', a);
        if (b == std::string::npos) b = ids.size();
        g_ids.push_back(ids.substr(a, b - a));
    }
    const size_t F = (size_t) h[4], N = (size_t) h[5], V = N + (size_t) wide, cells = F * (size_t) h[2] * (size_t) h[3];
    if (g_ids.size() != F) { err = "minilora: the ids do not match the facts"; return false; }
    uint16_t* half = nullptr;
    if (!upload(f.get(), g_w, F * V) || !upload(f.get(), g_b, F) || !upload(f.get(), g_has, F) || !upload(f.get(), g_A, cells * (size_t) h[6]) ||
        !upload(f.get(), g_B, cells * N) ||
        (wide > 0 && (!upload(f.get(), half, (size_t) wide * N) || cudaMalloc(&g_R, (size_t) wide * N * sizeof(float)) != cudaSuccess ||
                      cudaMalloc(&g_v, kPromptRows * V * sizeof(float)) != cudaSuccess || cudaMalloc(&g_s, kPromptRows * F * sizeof(float)) != cudaSuccess)) || cudaMalloc(&g_state, sizeof(State)) != cudaSuccess ||
        cudaMalloc(&g_top, F * sizeof(unsigned int)) != cudaSuccess ||
        cudaMalloc(&g_pend, F * kPending * sizeof(unsigned int)) != cudaSuccess) {
        err = "minilora: a short file, or no room on the device";
        return false;
    }
    if (wide > 0) {
        to_float_kernel<<<4096, THREADS>>>(half, g_R, (int64_t) wide * (int64_t) N);
        if (cudaDeviceSynchronize() != cudaSuccess || cudaFree(half) != cudaSuccess) { err = "minilora: the wide keys could not be prepared"; return false; }
    }
    g_info.gate_layer = h[0]; g_info.first = h[1]; g_info.n_layers = h[2]; g_info.rank = h[3]; g_info.n_facts = h[4];
    g_info.n_embd = h[5]; g_info.n_in = h[6]; g_info.wide = wide; g_info.loaded = true;
    minilora_begin(0, false);
    std::fprintf(stderr, "strata: minilora: %d facts, rank %d, layers %d-%d, key at layer %d (%d numbers), cut %.4f, %.0f MiB on the device\n", h[4], h[3],
                 h[1], h[1] + h[2] - 1, h[0], (int) V, g_cut, (double) (cells * ((size_t) h[6] + N) * 2 + F * V * 4 + (size_t) wide * N * 4) / 1048576.0);
    return true;
}

void minilora_begin(int64_t n_prompt, bool on) {
    if (!g_info.loaded) return;
    State s{};
    s.prompt = (int) n_prompt; s.on = on ? 1 : 0; s.most = 1; s.mix = kPick; s.scale = 1.0f;
    for (int& o : s.open) o = -1;
    for (int& o : s.pending) o = -1;
    // tests: STRATA_MINILORA_SWITCH=<file>, read at every request: "most=<1-8> next=<cut of the further facts> along=<0|1> told=<id,id> mix=<0-6> scale=<x>" (told=- : all shut)
    static const char* const path = std::getenv("STRATA_MINILORA_SWITCH");
    if (on && path != nullptr) {
        if (std::unique_ptr<std::FILE, Close> f{std::fopen(path, "r")}; f) {
            char buf[1024] = {};
            buf[std::fread(buf, 1, sizeof buf - 1, f.get())] = 0;
            std::fprintf(stderr, "strata: minilora: asked %.200s\n", std::string(buf).substr(0, std::strcspn(buf, "\n")).c_str());   // the caller may change the file now
            if (const char* q = std::strstr(buf, "most=")) s.most = std::max(1, std::min(kMaxOpen, std::atoi(q + 5)));
            if (const char* q = std::strstr(buf, "next=")) s.next = std::strtof(q + 5, nullptr);
            if (const char* q = std::strstr(buf, "along=")) s.along = std::atoi(q + 6) != 0;
            if (const char* q = std::strstr(buf, "mix=")) s.mix = std::max(0, std::min((int) kKey, std::atoi(q + 4)));
            if (const char* q = std::strstr(buf, "scale=")) s.scale = std::strtof(q + 6, nullptr);
            if (const char* q = std::strstr(buf, "told=")) {
                s.told = 1;
                const std::string ids = std::string(q + 5).substr(0, std::strcspn(q + 5, " \n"));
                for (size_t a = 0, b, n = 0; a < ids.size() && n < (size_t) kMaxOpen; a = b + 1) {
                    b = std::min(ids.find(',', a), ids.size());
                    const auto it = std::find(g_ids.begin(), g_ids.end(), ids.substr(a, b - a));
                    if (it != g_ids.end()) s.open[n++] = (int) (it - g_ids.begin());
                    s.most = std::max(s.most, (int) n);
                }
            }
        }
    }
    if (cudaDeviceSynchronize() != cudaSuccess || cudaMemset(g_top, 0, (size_t) g_info.n_facts * sizeof(unsigned int)) != cudaSuccess || cudaMemcpy(g_state, &s, sizeof s, cudaMemcpyHostToDevice) != cudaSuccess)
        throw std::runtime_error("minilora: the request's state could not be set");
}

std::string minilora_report(float& score, long long& rows) {
    State s{};
    score = 0.0f; rows = 0;
    if (!g_info.loaded || cudaDeviceSynchronize() != cudaSuccess || cudaMemcpy(&s, g_state, sizeof s, cudaMemcpyDeviceToHost) != cudaSuccess || s.best == 0) return "";
    score = unordered_((unsigned int) (s.best >> 32));
    rows = (long long) s.rows;
    static const bool top = std::getenv("STRATA_MINILORA_TOP") != nullptr;   // tests: the eight highest facts and their scores, opened or not
    if (top) {
        std::vector<unsigned int> h((size_t) g_info.n_facts);
        if (cudaMemcpy(h.data(), g_top, h.size() * sizeof(unsigned int), cudaMemcpyDeviceToHost) == cudaSuccess) {
            std::vector<int> o(h.size());
            for (size_t i = 0; i < o.size(); ++i) o[i] = (int) i;
            std::sort(o.begin(), o.end(), [&](int a, int b) { return h[(size_t) a] > h[(size_t) b]; });
            std::string line;
            char one[96];
            for (size_t i = 0; i < std::min<size_t>(8, o.size()); ++i) {
                std::snprintf(one, sizeof one, " %.40s:%.3f", g_ids[(size_t) o[i]].c_str(), unordered_(h[(size_t) o[i]]));
                line += one;
            }
            std::fprintf(stderr, "strata: minilora top:%s\n", line.c_str());
        }
    }
    if (top && s.most > 1 && s.open[1] >= 0) {
        std::string line;
        for (int slot = 0; slot < s.most; ++slot)
            if (s.open[slot] >= 0) line += " " + g_ids[(size_t) s.open[slot]] + ":" + std::to_string(s.won[slot]);
        std::fprintf(stderr, "strata: minilora acted:%s\n", line.c_str());
    }
    std::string out;
    for (int slot = 0; slot < s.most; ++slot)
        if (s.open[slot] >= 0) out += (out.empty() ? "" : ",") + g_ids[(size_t) s.open[slot]];
    return out;
}

void minilora_gate(const float* x, int64_t T, const int32_t* pos, int pos_stride, int64_t p0, void* stream) {
    commit_kernel<<<1, 1, 0, (cudaStream_t) stream>>>(g_state, g_top, g_pend, g_info.n_facts, pos, (long long) p0);
    const int n = (int) g_info.n_embd, wide = g_info.wide;
#ifdef STRATA_USE_HIP
    if (wide > 0 && pos == nullptr && T >= kWideRows / 4) {   // a chunk of a prompt
        static hipblasHandle_t blas = nullptr;
        const auto ok = [](hipblasStatus_t e) { if (e != HIPBLAS_STATUS_SUCCESS) throw std::runtime_error("minilora: a matrix product failed"); };
        if (blas == nullptr) ok(hipblasCreate(&blas));
        ok(hipblasSetStream(blas, (hipStream_t) stream));
        const float one = 1.0f, zero = 0.0f;
        const int width = n + wide, facts = g_info.n_facts;
        for (int64_t a = 0; a < T; a += kPromptRows) {
            const int rows = (int) std::min<int64_t>(kPromptRows, T - a);
            const float* xa = x + a * n;
            ok(hipblasSgemm(blas, HIPBLAS_OP_T, HIPBLAS_OP_N, wide, rows, n, &one, g_R, n, xa, n, &zero, g_v + n, width));
            rectify_kernel<<<(unsigned) rows, THREADS, 0, (cudaStream_t) stream>>>(xa, g_v, n, wide);
            ok(hipblasSgemm(blas, HIPBLAS_OP_T, HIPBLAS_OP_N, facts, rows, width, &one, g_w, width, g_v, width, &zero, g_s, facts));
            score_kernel<<<(unsigned) rows, THREADS, 0, (cudaStream_t) stream>>>(g_v, g_s, g_b, g_state, g_top, facts, width, (long long) (p0 + a));
        }
        choose_kernel<<<1, 1, 0, (cudaStream_t) stream>>>(g_state, g_top, g_cut, facts);
        check("minilora_gate");
        return;
    }
#endif
    for (int64_t a = 0; a < T; a += wide > 0 ? kWideRows : T) {
        const int64_t rows = wide > 0 ? std::min<int64_t>(kWideRows, T - a) : T;
        const float* v = x + a * n;
        const int32_t* q = pos != nullptr ? pos + a * pos_stride : nullptr;
        if (wide > 0) {
            widen_kernel<<<(unsigned) wide, kWideRows, 0, (cudaStream_t) stream>>>(v, g_R, g_v, g_state, (int) rows, n, wide, q, pos_stride, (long long) (p0 + a));
            v = g_v;
        }
        gate_kernel<<<dim3((unsigned) rows, (unsigned) g_info.n_facts), THREADS, 0, (cudaStream_t) stream>>>(v, g_w, g_b, g_state, g_top, g_pend, g_info.n_facts,
                                                                                                             n + wide, q, pos_stride, (long long) (p0 + a));
    }
    choose_kernel<<<1, 1, 0, (cudaStream_t) stream>>>(g_state, g_top, g_cut, g_info.n_facts);
    check("minilora_gate");
}

void minilora_apply(int64_t layer, const float* k, const uint16_t* k_half, int64_t ldk, float* y, int64_t T, const int32_t* pos,
                    int pos_stride, int64_t p0, void* stream) {
    const int l = (int) layer - g_info.first;
    if (k_half != nullptr)
        apply_kernel<true><<<(unsigned) T, THREADS, 0, (cudaStream_t) stream>>>(k_half, ldk, y, g_A, g_B, g_has, g_state, l, g_info.n_layers,
                                                                                g_info.rank, (int) g_info.n_in, (int) g_info.n_embd, pos, pos_stride, (long long) p0, g_pend, g_info.n_facts);
    else
        apply_kernel<false><<<(unsigned) T, THREADS, 0, (cudaStream_t) stream>>>(k, ldk, y, g_A, g_B, g_has, g_state, l, g_info.n_layers,
                                                                                 g_info.rank, (int) g_info.n_in, (int) g_info.n_embd, pos, pos_stride, (long long) p0, g_pend, g_info.n_facts);
    check("minilora_apply");
}

}  // namespace strata::kernels
