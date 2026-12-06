// Out-of-process Barco helper protocol for Strata RemoteExperts.
// Transport: Unix domain stream socket, little-endian framed messages.
//
// Frame: u32 nbytes (payload only) | u32 type | payload
#pragma once
#include <cstdint>

namespace barco_helper {

enum class Msg : uint32_t {
  Hello = 1,       // -> HelloAck
  HelloAck = 2,    // device name, free_mib
  Alloc = 3,       // u64 bytes -> AllocAck (handle)
  AllocAck = 4,    // u64 handle
  Upload = 5,      // u64 handle, u64 off, bytes...
  UploadAck = 6,
  Gemv = 7,        // handleA, handleX, handleY, m, n  (FP32 row-major)
  GemvAck = 8,
  Download = 9,    // handle, off, nbytes -> DownloadAck + bytes
  DownloadAck = 10,
  Free = 11,       // handle -> FreeAck
  FreeAck = 12,
  // Qwen4 q4_lite native experts (Q8_0/Q8_0): RemoteExperts-shaped IPC
  Config = 13,     // n_embd, n_ff, gu_type, d_type -> ConfigAck
  ConfigAck = 14,
  Admit = 15,      // i32 layer, i32 expert + blob bytes -> AdmitAck
  AdmitAck = 16,   // u64 handle (device blob)
  ExpertBegin = 17,// layer, n_tok, k, ids[], x[] -> ExpertBeginAck
  ExpertBeginAck = 18, // owned mask + compact row map
  ExpertFinish = 19,   // -> ExpertFinishAck + float rows
  ExpertFinishAck = 20,
  Error = 255,     // utf-8 message
};

#pragma pack(push, 1)
struct HelloAckPayload {
  uint32_t free_mib;
  uint32_t name_len; // followed by name_len bytes (no NUL required)
};
struct AllocPayload {
  uint64_t bytes;
};
struct AllocAckPayload {
  uint64_t handle;
};
struct UploadPayload {
  uint64_t handle;
  uint64_t offset;
  // followed by data
};
struct GemvPayload {
  uint64_t handle_a;
  uint64_t handle_x;
  uint64_t handle_y;
  uint32_t m;
  uint32_t n;
};
struct DownloadPayload {
  uint64_t handle;
  uint64_t offset;
  uint64_t nbytes;
};
struct FreePayload {
  uint64_t handle;
};
struct ConfigPayload {
  uint32_t n_embd;
  uint32_t n_ff;
  uint32_t gu_type; // ggml type (8 = Q8_0)
  uint32_t d_type;
};
struct AdmitPayload {
  int32_t layer;
  int32_t expert;
  // followed by blob bytes (nbytes - sizeof(AdmitPayload))
};
struct AdmitAckPayload {
  uint64_t handle;
};
struct ExpertBeginPayload {
  int32_t layer;
  int32_t n_tok;
  int32_t k;
  // followed by int32 ids[n_tok * k]
  // followed by float x[n_tok * n_embd]
};
// ExpertBeginAck: u32 n_owned, u32 n_compact,
//   uint8 owned[n_tok*k], int32 original_row[n_compact]
// ExpertFinishAck: float out[n_compact * n_embd]
#pragma pack(pop)

inline constexpr const char* kDefaultSock = "/tmp/barco-hip-helper.sock";

/// Q8_0 row bytes for `n` elements (ggml block_q8_0: half + 32 int8).
inline uint64_t q8_0_row_bytes(uint32_t n) {
  return (n % 32u == 0u) ? (uint64_t)(n / 32u) * 34ull : 0ull;
}

inline uint64_t q8_0_blob_bytes(uint32_t n_embd, uint32_t n_ff) {
  const uint64_t gu = q8_0_row_bytes(n_embd);
  const uint64_t d = q8_0_row_bytes(n_ff);
  if (!gu || !d) return 0;
  return 2ull * n_ff * gu + (uint64_t)n_embd * d;
}

} // namespace barco_helper
