#pragma once

#include <cstdint>
#include <cstring>
#include <string_view>

namespace gt3 {

class Fingerprint {
public:
    void bytes(std::string_view data) {
        for (unsigned char value : data) {
            byte(value);
        }
    }

    void integer(std::uint64_t value) {
        for (int i = 0; i < 8; ++i) {
            byte(static_cast<unsigned char>(value & 0xffU));
            value >>= 8;
        }
    }

    void real(double value) {
        std::uint64_t bits;
        static_assert(sizeof(value) == sizeof(bits));
        std::memcpy(&bits, &value, sizeof(bits));
        integer(bits);
    }

    std::uint64_t value() const { return hash_; }

private:
    void byte(unsigned char value) { hash_ = (hash_ ^ value) * 1099511628211ULL; }

    std::uint64_t hash_ = 14695981039346656037ULL;
};

}
