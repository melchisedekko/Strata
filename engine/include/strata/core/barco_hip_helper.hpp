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
#pragma pack(pop)

inline constexpr const char* kDefaultSock = "/tmp/barco-hip-helper.sock";

} // namespace barco_helper
