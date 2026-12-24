#pragma once

#include <cstdint>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace nax {

// Self-contained RFC 1950 (zlib) + RFC 1951 (DEFLATE) decompressor with Adler-32 verification.
namespace detail {

struct BitReader {
    const uint8_t* data;
    size_t size;
    size_t pos = 0;
    uint32_t bit_buf = 0;
    int bit_cnt = 0;

    uint32_t read_bits(int n) {
        while (bit_cnt < n) {
            if (pos >= size) {
                throw std::runtime_error("Zlib stream truncated while reading bits");
            }
            bit_buf |= static_cast<uint32_t>(data[pos++]) << bit_cnt;
            bit_cnt += 8;
        }
        uint32_t val = bit_buf & ((1u << n) - 1u);
        bit_buf >>= n;
        bit_cnt -= n;
        return val;
    }

    void align_byte() {
        bit_buf = 0;
        bit_cnt = 0;
    }

    uint16_t read_u16_aligned() {
        align_byte();
        if (pos + 2 > size) {
            throw std::runtime_error("Zlib stream truncated while reading stored block header");
        }
        uint16_t v = static_cast<uint16_t>(data[pos]) | (static_cast<uint16_t>(data[pos + 1]) << 8);
        pos += 2;
        return v;
    }
};

struct HuffTable {
    static constexpr int MAX_BITS = 15;
    int counts[MAX_BITS + 1] = {};
    int offsets[MAX_BITS + 1] = {};
    std::vector<uint16_t> symbols;

    void build(const uint8_t* lengths, int num_syms) {
        std::memset(counts, 0, sizeof(counts));
        int total = 0;
        for (int i = 0; i < num_syms; ++i) {
            if (lengths[i] > MAX_BITS) {
                throw std::runtime_error("Invalid Huffman code length");
            }
            if (lengths[i] > 0) {
                counts[lengths[i]]++;
                total++;
            }
        }
        int off = 0;
        for (int b = 1; b <= MAX_BITS; ++b) {
            offsets[b] = off;
            off += counts[b];
        }
        symbols.assign(total, 0);
        int cur[MAX_BITS + 1];
        std::memcpy(cur, offsets, sizeof(cur));
        for (int i = 0; i < num_syms; ++i) {
            int len = lengths[i];
            if (len > 0) {
                symbols[cur[len]++] = static_cast<uint16_t>(i);
            }
        }
    }

    int decode(BitReader& br) const {
        int code = 0;
        int first = 0;
        int index = 0;
        for (int len = 1; len <= MAX_BITS; ++len) {
            code |= static_cast<int>(br.read_bits(1));
            int cnt = counts[len];
            if (code - cnt < first) {
                return symbols[index + (code - first)];
            }
            index += cnt;
            first += cnt;
            first <<= 1;
            code <<= 1;
        }
        throw std::runtime_error("Invalid Huffman code in deflate stream");
    }
};

inline uint32_t adler32(const uint8_t* data, size_t len) {
    constexpr uint32_t MOD_ADLER = 65521;
    uint32_t a = 1, b = 0;
    size_t i = 0;
    while (i < len) {
        size_t chunk = len - i;
        if (chunk > 5552) chunk = 5552;
        for (size_t k = 0; k < chunk; ++k) {
            a += data[i + k];
            b += a;
        }
        a %= MOD_ADLER;
        b %= MOD_ADLER;
        i += chunk;
    }
    return (b << 16) | a;
}

inline void decode_huffman_block(
    BitReader& br,
    const HuffTable& litlen,
    const HuffTable& dist,
    std::vector<uint8_t>& out,
    std::optional<size_t> max_out
) {
    static constexpr uint16_t LEN_BASE[29] = {
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
        35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258
    };
    static constexpr uint8_t LEN_EXTRA[29] = {
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
        3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0
    };
    static constexpr uint16_t DIST_BASE[30] = {
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
        257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
        8193, 12289, 16385, 24577
    };
    static constexpr uint8_t DIST_EXTRA[30] = {
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
        7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13
    };

    for (;;) {
        int sym = litlen.decode(br);
        if (sym < 256) {
            if (max_out.has_value() && out.size() >= *max_out) {
                throw std::runtime_error("Deflate output exceeded expected size");
            }
            out.push_back(static_cast<uint8_t>(sym));
        } else if (sym == 256) {
            return;
        } else {
            int lidx = sym - 257;
            if (lidx < 0 || lidx >= 29) {
                throw std::runtime_error("Invalid length symbol in deflate stream");
            }
            size_t length = LEN_BASE[lidx] + br.read_bits(LEN_EXTRA[lidx]);
            int didx = dist.decode(br);
            if (didx < 0 || didx >= 30) {
                throw std::runtime_error("Invalid distance symbol in deflate stream");
            }
            size_t distance = DIST_BASE[didx] + br.read_bits(DIST_EXTRA[didx]);
            if (distance == 0 || distance > out.size()) {
                throw std::runtime_error("Invalid back-reference distance in deflate stream");
            }
            if (max_out.has_value() && out.size() + length > *max_out) {
                throw std::runtime_error("Deflate back-reference exceeded expected size");
            }
            size_t start = out.size() - distance;
            out.reserve(out.size() + length);
            for (size_t k = 0; k < length; ++k) {
                out.push_back(out[start + k]);
            }
        }
    }
}

}  // namespace detail

inline std::vector<uint8_t> inflate_zlib(
    const uint8_t* src,
    size_t src_len,
    std::optional<size_t> expected_out_size = std::nullopt
) {
    if (src_len < 6) {
        throw std::runtime_error("Zlib input too short");
    }
    uint8_t cmf = src[0];
    uint8_t flg = src[1];
    if ((cmf & 0x0F) != 8) {
        throw std::runtime_error("Unsupported zlib compression method");
    }
    if (((static_cast<uint32_t>(cmf) << 8) | flg) % 31 != 0) {
        throw std::runtime_error("Invalid zlib header checksum");
    }
    if (flg & 0x20) {
        throw std::runtime_error("Preset zlib dictionary is not supported");
    }

    detail::BitReader br{src + 2, src_len - 6};
    std::vector<uint8_t> out;
    if (expected_out_size.has_value()) {
        out.reserve(*expected_out_size);
    }

    static constexpr uint8_t CL_ORDER[19] = {
        16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15
    };

    uint32_t bfinal = 0;
    do {
        bfinal = br.read_bits(1);
        uint32_t btype = br.read_bits(2);
        if (btype == 0) {
            uint16_t len = br.read_u16_aligned();
            uint16_t nlen = br.read_u16_aligned();
            if (static_cast<uint16_t>(~len) != nlen) {
                throw std::runtime_error("Corrupt stored block length in deflate stream");
            }
            if (br.pos + len > br.size) {
                throw std::runtime_error("Stored block truncated in deflate stream");
            }
            if (expected_out_size.has_value() && out.size() + len > *expected_out_size) {
                throw std::runtime_error("Stored block exceeded expected size");
            }
            out.insert(out.end(), br.data + br.pos, br.data + br.pos + len);
            br.pos += len;
        } else if (btype == 1) {
            uint8_t ll[288];
            for (int i = 0; i <= 143; ++i) ll[i] = 8;
            for (int i = 144; i <= 255; ++i) ll[i] = 9;
            for (int i = 256; i <= 279; ++i) ll[i] = 7;
            for (int i = 280; i <= 287; ++i) ll[i] = 8;
            uint8_t dl[32];
            std::memset(dl, 5, sizeof(dl));
            detail::HuffTable litlen, dist;
            litlen.build(ll, 288);
            dist.build(dl, 32);
            detail::decode_huffman_block(br, litlen, dist, out, expected_out_size);
        } else if (btype == 2) {
            int hlit = static_cast<int>(br.read_bits(5)) + 257;
            int hdist = static_cast<int>(br.read_bits(5)) + 1;
            int hclen = static_cast<int>(br.read_bits(4)) + 4;
            if (hlit > 286 || hdist > 30) {
                throw std::runtime_error("Invalid dynamic Huffman table sizes");
            }
            uint8_t cl_lens[19] = {};
            for (int i = 0; i < hclen; ++i) {
                cl_lens[CL_ORDER[i]] = static_cast<uint8_t>(br.read_bits(3));
            }
            detail::HuffTable cl_tab;
            cl_tab.build(cl_lens, 19);

            std::vector<uint8_t> lens(hlit + hdist, 0);
            int idx = 0;
            while (idx < hlit + hdist) {
                int sym = cl_tab.decode(br);
                if (sym < 16) {
                    lens[idx++] = static_cast<uint8_t>(sym);
                } else if (sym == 16) {
                    if (idx == 0) {
                        throw std::runtime_error("Invalid repeat code in dynamic Huffman table");
                    }
                    int rep = static_cast<int>(br.read_bits(2)) + 3;
                    uint8_t prev = lens[idx - 1];
                    if (idx + rep > hlit + hdist) {
                        throw std::runtime_error("Dynamic Huffman length overflow");
                    }
                    for (int k = 0; k < rep; ++k) lens[idx++] = prev;
                } else if (sym == 17) {
                    int rep = static_cast<int>(br.read_bits(3)) + 3;
                    if (idx + rep > hlit + hdist) {
                        throw std::runtime_error("Dynamic Huffman zero-repeat overflow");
                    }
                    idx += rep;
                } else if (sym == 18) {
                    int rep = static_cast<int>(br.read_bits(7)) + 11;
                    if (idx + rep > hlit + hdist) {
                        throw std::runtime_error("Dynamic Huffman long zero-repeat overflow");
                    }
                    idx += rep;
                } else {
                    throw std::runtime_error("Invalid code-length symbol");
                }
            }
            detail::HuffTable litlen, dist;
            litlen.build(lens.data(), hlit);
            dist.build(lens.data() + hlit, hdist);
            detail::decode_huffman_block(br, litlen, dist, out, expected_out_size);
        } else {
            throw std::runtime_error("Invalid deflate block type (3)");
        }
    } while (!bfinal);

    uint32_t expected_adler =
        (static_cast<uint32_t>(src[src_len - 4]) << 24) |
        (static_cast<uint32_t>(src[src_len - 3]) << 16) |
        (static_cast<uint32_t>(src[src_len - 2]) << 8) |
        static_cast<uint32_t>(src[src_len - 1]);
    uint32_t actual_adler = detail::adler32(out.data(), out.size());
    if (actual_adler != expected_adler) {
        throw std::runtime_error("Zlib Adler-32 checksum mismatch");
    }
    return out;
}

}  // namespace nax
