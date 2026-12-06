#pragma once
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace strata::core::barco {

/// Probe the out-of-process chipStar Barco helper (gfx803). False => err set.
bool helper_probe(const char* sock_path, std::string& name, uint32_t& free_mib, std::string& err);

/// Persistent Unix-socket session for Q8_0 expert admit/begin/finish.
class HelperSession {
public:
    HelperSession() = default;
    ~HelperSession() { close(); }
    HelperSession(const HelperSession&) = delete;
    HelperSession& operator=(const HelperSession&) = delete;

    bool open(const char* sock_path, std::string& err);
    void close();
    bool ok() const { return fd_ >= 0; }
    const std::string& name() const { return name_; }
    uint32_t free_mib() const { return free_mib_; }

    bool config(uint32_t n_embd, uint32_t n_ff, uint32_t gu_type, uint32_t d_type, std::string& err);
    bool admit(int32_t layer, int32_t expert, const uint8_t* blob, size_t nbytes, std::string& err);
    /// After success: owned[i] set for claimed routing rows; original_row maps compact -> routing index.
    bool begin(int32_t layer, int32_t n_tok, int32_t k, const int32_t* ids, const float* x,
               std::vector<uint8_t>& owned, std::vector<int32_t>& original_row, std::string& err);
    bool finish(float* compact_out, size_t compact_floats, std::string& err);

private:
    int fd_ = -1;
    std::string name_;
    uint32_t free_mib_ = 0;
    uint32_t n_embd_ = 0;
    size_t pending_compact_ = 0;
};

} // namespace strata::core::barco
