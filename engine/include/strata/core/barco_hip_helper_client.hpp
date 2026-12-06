#pragma once
#include <cstdint>
#include <string>
namespace strata::core::barco {
/// Probe the out-of-process chipStar Barco helper (gfx803). False => err set.
bool helper_probe(const char *sock_path, std::string &name, uint32_t &free_mib, std::string &err);
}
