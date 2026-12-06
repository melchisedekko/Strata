// Unix-socket client for gfx803 barco_hip_helper_server (chipStar / rusticl Barco).
#include "strata/core/barco_hip_helper.hpp"
#include "strata/core/barco_hip_helper_client.hpp"

#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <vector>

namespace strata::core {
namespace barco {

using barco_helper::Msg;
using barco_helper::HelloAckPayload;
using barco_helper::ConfigPayload;
using barco_helper::AdmitPayload;
using barco_helper::AdmitAckPayload;
using barco_helper::ExpertBeginPayload;

static bool write_all(int fd, const void* p, size_t n) {
    const char* c = (const char*)p;
    while (n) {
        ssize_t w = ::write(fd, c, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        c += w;
        n -= (size_t)w;
    }
    return true;
}
static bool read_all(int fd, void* p, size_t n) {
    char* c = (char*)p;
    while (n) {
        ssize_t r = ::read(fd, c, n);
        if (r == 0) return false;
        if (r < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        c += r;
        n -= (size_t)r;
    }
    return true;
}
static bool send_msg(int fd, Msg type, const void* payload, uint32_t nbytes) {
    uint32_t hdr[2] = {nbytes, (uint32_t)type};
    return write_all(fd, hdr, sizeof(hdr)) && (nbytes == 0 || write_all(fd, payload, nbytes));
}
static bool recv_msg(int fd, Msg& type, std::vector<uint8_t>& payload, std::string& err) {
    uint32_t hdr[2];
    if (!read_all(fd, hdr, sizeof(hdr))) {
        err = "read hdr";
        return false;
    }
    type = (Msg)hdr[1];
    payload.resize(hdr[0]);
    if (hdr[0] && !read_all(fd, payload.data(), hdr[0])) {
        err = "read body";
        return false;
    }
    if (type == Msg::Error) {
        err.assign((char*)payload.data(), payload.size());
        return false;
    }
    return true;
}

bool helper_probe(const char* sock_path, std::string& name, uint32_t& free_mib, std::string& err) {
    HelperSession s;
    if (!s.open(sock_path, err)) return false;
    name = s.name();
    free_mib = s.free_mib();
    return true;
}

bool HelperSession::open(const char* sock_path, std::string& err) {
    close();
    fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd_ < 0) {
        err = "socket";
        return false;
    }
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s",
                  sock_path ? sock_path : barco_helper::kDefaultSock);
    if (::connect(fd_, (sockaddr*)&addr, sizeof(addr)) < 0) {
        err = std::string("connect ") + addr.sun_path + ": " + std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        return false;
    }
    if (!send_msg(fd_, Msg::Hello, nullptr, 0)) {
        err = "hello write";
        close();
        return false;
    }
    Msg type;
    std::vector<uint8_t> payload;
    if (!recv_msg(fd_, type, payload, err) || type != Msg::HelloAck ||
        payload.size() < sizeof(HelloAckPayload)) {
        if (err.empty()) err = "bad hello ack";
        close();
        return false;
    }
    HelloAckPayload ack{};
    std::memcpy(&ack, payload.data(), sizeof(ack));
    free_mib_ = ack.free_mib;
    name_.assign((char*)payload.data() + sizeof(ack), ack.name_len);
    return true;
}

void HelperSession::close() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    name_.clear();
    free_mib_ = 0;
    n_embd_ = 0;
    pending_compact_ = 0;
}

bool HelperSession::config(uint32_t n_embd, uint32_t n_ff, uint32_t gu_type, uint32_t d_type,
                           std::string& err) {
    if (fd_ < 0) {
        err = "not open";
        return false;
    }
    ConfigPayload cp{n_embd, n_ff, gu_type, d_type};
    if (!send_msg(fd_, Msg::Config, &cp, sizeof(cp))) {
        err = "config write";
        return false;
    }
    Msg type;
    std::vector<uint8_t> payload;
    if (!recv_msg(fd_, type, payload, err) || type != Msg::ConfigAck) {
        if (err.empty()) err = "config ack";
        return false;
    }
    n_embd_ = n_embd;
    return true;
}

bool HelperSession::admit(int32_t layer, int32_t expert, const uint8_t* blob, size_t nbytes,
                          std::string& err) {
    if (fd_ < 0 || !blob) {
        err = "admit bad state";
        return false;
    }
    std::vector<uint8_t> body(sizeof(AdmitPayload) + nbytes);
    AdmitPayload ap{layer, expert};
    std::memcpy(body.data(), &ap, sizeof(ap));
    std::memcpy(body.data() + sizeof(ap), blob, nbytes);
    if (!send_msg(fd_, Msg::Admit, body.data(), (uint32_t)body.size())) {
        err = "admit write";
        return false;
    }
    Msg type;
    std::vector<uint8_t> payload;
    if (!recv_msg(fd_, type, payload, err) || type != Msg::AdmitAck ||
        payload.size() < sizeof(AdmitAckPayload)) {
        if (err.empty()) err = "admit ack";
        return false;
    }
    return true;
}

bool HelperSession::begin(int32_t layer, int32_t n_tok, int32_t k, const int32_t* ids, const float* x,
                          std::vector<uint8_t>& owned, std::vector<int32_t>& original_row,
                          std::string& err) {
    if (fd_ < 0 || n_embd_ == 0 || !ids || !x) {
        err = "begin bad state";
        return false;
    }
    const int64_t n = (int64_t)n_tok * (int64_t)k;
    const size_t ids_bytes = (size_t)n * sizeof(int32_t);
    const size_t x_bytes = (size_t)n_tok * n_embd_ * sizeof(float);
    std::vector<uint8_t> body(sizeof(ExpertBeginPayload) + ids_bytes + x_bytes);
    ExpertBeginPayload bp{layer, n_tok, k};
    std::memcpy(body.data(), &bp, sizeof(bp));
    std::memcpy(body.data() + sizeof(bp), ids, ids_bytes);
    std::memcpy(body.data() + sizeof(bp) + ids_bytes, x, x_bytes);
    if (!send_msg(fd_, Msg::ExpertBegin, body.data(), (uint32_t)body.size())) {
        err = "begin write";
        return false;
    }
    Msg type;
    std::vector<uint8_t> payload;
    if (!recv_msg(fd_, type, payload, err) || type != Msg::ExpertBeginAck || payload.size() < 8) {
        if (err.empty()) err = "begin ack";
        return false;
    }
    uint32_t n_owned = 0, n_compact = 0;
    std::memcpy(&n_owned, payload.data(), 4);
    std::memcpy(&n_compact, payload.data() + 4, 4);
    const size_t need = 8 + (size_t)n + (size_t)n_compact * sizeof(int32_t);
    if (payload.size() < need) {
        err = "begin ack short";
        return false;
    }
    owned.assign(payload.begin() + 8, payload.begin() + 8 + (size_t)n);
    original_row.resize(n_compact);
    if (n_compact)
        std::memcpy(original_row.data(), payload.data() + 8 + (size_t)n,
                    (size_t)n_compact * sizeof(int32_t));
    pending_compact_ = n_compact;
    (void)n_owned;
    return true;
}

bool HelperSession::finish(float* compact_out, size_t compact_floats, std::string& err) {
    if (fd_ < 0) {
        err = "finish not open";
        return false;
    }
    if (pending_compact_ == 0) {
        // nothing claimed — still exchange Finish for protocol symmetry
    }
    if (!send_msg(fd_, Msg::ExpertFinish, nullptr, 0)) {
        err = "finish write";
        return false;
    }
    Msg type;
    std::vector<uint8_t> payload;
    if (!recv_msg(fd_, type, payload, err) || type != Msg::ExpertFinishAck) {
        if (err.empty()) err = "finish ack";
        return false;
    }
    if (payload.size() != compact_floats * sizeof(float)) {
        err = "finish size mismatch";
        return false;
    }
    if (compact_floats && compact_out) std::memcpy(compact_out, payload.data(), payload.size());
    pending_compact_ = 0;
    return true;
}

} // namespace barco
} // namespace strata::core
