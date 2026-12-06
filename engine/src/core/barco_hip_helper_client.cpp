// Thin Unix-socket client for gfx803 barco_hip_helper_server.
// Built into strata when STRATA_BARCO_HELPER is defined (personal fork path).
#include "strata/core/barco_hip_helper.hpp"

#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <string>
#include <vector>

namespace strata::core {
namespace barco {

using barco_helper::Msg;
using barco_helper::HelloAckPayload;

static bool write_all(int fd, const void *p, size_t n) {
  const char *c = (const char *)p;
  while (n) {
    ssize_t w = ::write(fd, c, n);
    if (w < 0) { if (errno == EINTR) continue; return false; }
    c += w; n -= (size_t)w;
  }
  return true;
}
static bool read_all(int fd, void *p, size_t n) {
  char *c = (char *)p;
  while (n) {
    ssize_t r = ::read(fd, c, n);
    if (r == 0) return false;
    if (r < 0) { if (errno == EINTR) continue; return false; }
    c += r; n -= (size_t)r;
  }
  return true;
}

bool helper_probe(const char *sock_path, std::string &name, uint32_t &free_mib, std::string &err) {
  int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (fd < 0) { err = "socket"; return false; }
  sockaddr_un addr{};
  addr.sun_family = AF_UNIX;
  std::snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sock_path ? sock_path : barco_helper::kDefaultSock);
  if (::connect(fd, (sockaddr *)&addr, sizeof(addr)) < 0) {
    err = std::string("connect ") + addr.sun_path + ": " + std::strerror(errno);
    ::close(fd);
    return false;
  }
  uint32_t hdr[2] = {0, (uint32_t)Msg::Hello};
  if (!write_all(fd, hdr, sizeof(hdr))) { err = "hello write"; ::close(fd); return false; }
  if (!read_all(fd, hdr, sizeof(hdr))) { err = "hello read hdr"; ::close(fd); return false; }
  std::vector<uint8_t> payload(hdr[0]);
  if (hdr[0] && !read_all(fd, payload.data(), hdr[0])) { err = "hello read body"; ::close(fd); return false; }
  ::close(fd);
  if ((Msg)hdr[1] != Msg::HelloAck || payload.size() < sizeof(HelloAckPayload)) {
    err = "bad hello ack";
    return false;
  }
  HelloAckPayload ack{};
  std::memcpy(&ack, payload.data(), sizeof(ack));
  free_mib = ack.free_mib;
  name.assign((char *)payload.data() + sizeof(ack), ack.name_len);
  return true;
}

} // namespace barco
} // namespace strata::core
