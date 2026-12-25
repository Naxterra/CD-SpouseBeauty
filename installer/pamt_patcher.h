#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "inflate_zlib.h"

#pragma comment(lib, "bcrypt.lib")

namespace nax {

namespace fs = std::filesystem;

inline constexpr const char* kBackupBinName = "nax_beauty_backup.bin";
inline constexpr const char* kStateJsonName = "nax_beauty_state.json";

inline std::string to_lower_ascii(std::string s) {
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return s;
}

inline std::string bytes_to_hex(const uint8_t* data, size_t len) {
    static constexpr char kHex[] = "0123456789abcdef";
    std::string out(len * 2, '0');
    for (size_t i = 0; i < len; ++i) {
        out[i * 2] = kHex[(data[i] >> 4) & 0xF];
        out[i * 2 + 1] = kHex[data[i] & 0xF];
    }
    return out;
}

inline std::array<uint8_t, 32> sha256_raw(const uint8_t* data, size_t len) {
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    std::array<uint8_t, 32> digest{};
    if (BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) != 0) {
        throw std::runtime_error("BCryptOpenAlgorithmProvider(SHA256) failed");
    }
    struct Guard {
        BCRYPT_ALG_HANDLE& a;
        BCRYPT_HASH_HANDLE& h;
        ~Guard() {
            if (h) BCryptDestroyHash(h);
            if (a) BCryptCloseAlgorithmProvider(a, 0);
        }
    } guard{hAlg, hHash};

    if (BCryptCreateHash(hAlg, &hHash, nullptr, 0, nullptr, 0, 0) != 0) {
        throw std::runtime_error("BCryptCreateHash failed");
    }
    if (len > 0) {
        if (BCryptHashData(hHash, const_cast<PUCHAR>(data), static_cast<ULONG>(len), 0) != 0) {
            throw std::runtime_error("BCryptHashData failed");
        }
    }
    if (BCryptFinishHash(hHash, digest.data(), static_cast<ULONG>(digest.size()), 0) != 0) {
        throw std::runtime_error("BCryptFinishHash failed");
    }
    return digest;
}

inline std::string sha256_hex(const std::vector<uint8_t>& buf) {
    auto d = sha256_raw(buf.data(), buf.size());
    return bytes_to_hex(d.data(), d.size());
}

inline std::string sha256_file_hex(const fs::path& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Cannot open file for SHA-256: " + path.string());
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    std::array<uint8_t, 32> digest{};
    if (BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) != 0) {
        throw std::runtime_error("BCryptOpenAlgorithmProvider(SHA256) failed");
    }
    struct Guard {
        BCRYPT_ALG_HANDLE& a;
        BCRYPT_HASH_HANDLE& h;
        ~Guard() {
            if (h) BCryptDestroyHash(h);
            if (a) BCryptCloseAlgorithmProvider(a, 0);
        }
    } guard{hAlg, hHash};

    if (BCryptCreateHash(hAlg, &hHash, nullptr, 0, nullptr, 0, 0) != 0) {
        throw std::runtime_error("BCryptCreateHash failed");
    }
    std::vector<uint8_t> buf(1024 * 1024);
    while (f) {
        f.read(reinterpret_cast<char*>(buf.data()), static_cast<std::streamsize>(buf.size()));
        auto n = f.gcount();
        if (n > 0) {
            if (BCryptHashData(hHash, buf.data(), static_cast<ULONG>(n), 0) != 0) {
                throw std::runtime_error("BCryptHashData failed");
            }
        }
    }
    if (BCryptFinishHash(hHash, digest.data(), static_cast<ULONG>(digest.size()), 0) != 0) {
        throw std::runtime_error("BCryptFinishHash failed");
    }
    return bytes_to_hex(digest.data(), digest.size());
}

inline uint32_t read_u32_le(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

inline uint16_t read_u16_le(const uint8_t* p) {
    return static_cast<uint16_t>(p[0]) | (static_cast<uint16_t>(p[1]) << 8);
}

struct PamtFileEntry {
    uint32_t index = 0;
    std::string full_path;
    uint32_t paz_offset = 0;
    uint32_t compressed_size = 0;
    uint32_t uncompressed_size = 0;
    uint16_t paz_id = 0;
    uint8_t flags = 0;
};

struct PamtArchive {
    std::unordered_map<std::string, PamtFileEntry> by_path;

    const PamtFileEntry* find(const std::string& vfs_path) const {
        auto it = by_path.find(to_lower_ascii(vfs_path));
        return it == by_path.end() ? nullptr : &it->second;
    }

    static std::pair<uint32_t, size_t> read_varint(const uint8_t* buf, size_t len, size_t pos) {
        uint32_t val = 0;
        int shift = 0;
        for (;;) {
            if (pos >= len) throw std::runtime_error("0.pamt varint truncated");
            uint8_t b = buf[pos++];
            val |= static_cast<uint32_t>(b & 0x7F) << shift;
            if ((b & 0x80) == 0) break;
            if (shift >= 28) throw std::runtime_error("0.pamt varint overflow");
            shift += 7;
        }
        return {val, pos};
    }

    static std::unordered_map<uint32_t, std::string> parse_trie_strtab(const uint8_t* buf, size_t len) {
        std::unordered_map<uint32_t, std::string> out;
        size_t pos = 0;
        while (pos < len) {
            uint32_t off = static_cast<uint32_t>(pos);
            auto [back, p1] = read_varint(buf, len, pos);
            auto [slen, p2] = read_varint(buf, len, p1);
            if (p2 + slen > len) throw std::runtime_error("0.pamt trie string truncated");
            std::string s(reinterpret_cast<const char*>(buf + p2), slen);
            pos = p2 + slen;
            if (back == 0) {
                out.emplace(off, std::move(s));
            } else {
                auto it = out.find(off - back);
                if (it != out.end()) {
                    out.emplace(off, it->second + s);
                } else {
                    out.emplace(off, std::move(s));
                }
            }
        }
        return out;
    }

    static PamtArchive load(const fs::path& pamt_path) {
        std::ifstream f(pamt_path, std::ios::binary | std::ios::ate);
        if (!f) throw std::runtime_error("Cannot open 0.pamt: " + pamt_path.string());
        auto sz = static_cast<size_t>(f.tellg());
        if (sz < 28) throw std::runtime_error("0.pamt file too small");
        f.seekg(0);
        std::vector<uint8_t> raw(sz);
        f.read(reinterpret_cast<char*>(raw.data()), static_cast<std::streamsize>(sz));

        size_t pos = 0;
        uint32_t paz_cnt = read_u32_le(raw.data() + 4);
        pos += 12;
        pos += static_cast<size_t>(paz_cnt) * 12;
        if (pos + 4 > sz) throw std::runtime_error("0.pamt truncated before dir table");

        uint32_t fdir_sz = read_u32_le(raw.data() + pos);
        pos += 4;
        if (pos + fdir_sz + 4 > sz) throw std::runtime_error("0.pamt truncated in dir table");
        auto dirs = parse_trie_strtab(raw.data() + pos, fdir_sz);
        pos += fdir_sz;

        uint32_t fname_sz = read_u32_le(raw.data() + pos);
        pos += 4;
        if (pos + fname_sz + 4 > sz) throw std::runtime_error("0.pamt truncated in name table");
        auto names = parse_trie_strtab(raw.data() + pos, fname_sz);
        pos += fname_sz;

        uint32_t fcnt = read_u32_le(raw.data() + pos);
        pos += 4;
        struct FolderRec {
            uint32_t first_file;
            uint32_t file_count;
            std::string path;
        };
        if (pos + static_cast<size_t>(fcnt) * 16 + 4 > sz) {
            throw std::runtime_error("0.pamt truncated in folder table");
        }
        std::vector<FolderRec> folders;
        folders.reserve(fcnt);
        for (uint32_t i = 0; i < fcnt; ++i) {
            uint32_t noff = read_u32_le(raw.data() + pos + 4);
            uint32_t fidx = read_u32_le(raw.data() + pos + 8);
            uint32_t fnum = read_u32_le(raw.data() + pos + 12);
            pos += 16;
            auto it = dirs.find(noff);
            folders.push_back({fidx, fnum, it != dirs.end() ? it->second : std::string()});
        }

        uint32_t total_files = read_u32_le(raw.data() + pos);
        pos += 4;
        size_t file_table_offset = pos;
        size_t ext_base = file_table_offset + static_cast<size_t>(total_files) * 20;
        if (ext_base + 4 > sz) throw std::runtime_error("0.pamt truncated in file table");
        uint32_t ext_sz = read_u32_le(raw.data() + ext_base);
        if (ext_base + 4 + ext_sz > sz) throw std::runtime_error("0.pamt truncated in extension table");

        std::vector<std::string> ext_list;
        {
            const char* eb = reinterpret_cast<const char*>(raw.data() + ext_base + 4);
            size_t start = 0;
            for (size_t i = 0; i <= ext_sz; ++i) {
                if (i == ext_sz || eb[i] == '\0') {
                    ext_list.emplace_back(eb + start, i - start);
                    start = i + 1;
                }
            }
        }

        PamtArchive arc;
        arc.by_path.reserve(total_files);
        for (const auto& folder : folders) {
            uint64_t end_idx = static_cast<uint64_t>(folder.first_file) + folder.file_count;
            if (end_idx > total_files) {
                throw std::runtime_error("0.pamt folder file range exceeds total_files");
            }
            for (uint64_t idx = folder.first_file; idx < end_idx; ++idx) {
                const uint8_t* rec = raw.data() + file_table_offset + static_cast<size_t>(idx) * 20;
                uint32_t noff = read_u32_le(rec + 0);
                uint32_t off = read_u32_le(rec + 4);
                uint32_t csz = read_u32_le(rec + 8);
                uint32_t usz = read_u32_le(rec + 12);
                uint16_t pid = read_u16_le(rec + 16);
                uint8_t flg = rec[18];
                uint8_t eoff = rec[19];

                auto nit = names.find(noff);
                std::string nm = nit != names.end() ? nit->second : std::string();
                std::string ext = (eoff < ext_list.size()) ? ext_list[eoff] : std::string();
                std::string full = folder.path.empty() ? (nm + ext) : (folder.path + "/" + nm + ext);

                PamtFileEntry fe;
                fe.index = static_cast<uint32_t>(idx);
                fe.full_path = full;
                fe.paz_offset = off;
                fe.compressed_size = csz;
                fe.uncompressed_size = usz;
                fe.paz_id = pid;
                fe.flags = flg;
                arc.by_path.emplace(to_lower_ascii(full), std::move(fe));
            }
        }
        return arc;
    }
};

struct NaxpEntry {
    std::string vfs_path;
    uint32_t flags = 0;
    uint32_t raw_size = 0;
    std::array<uint8_t, 32> vanilla_sha256{};
    std::array<uint8_t, 32> patched_sha256{};
    std::vector<uint8_t> zdelta;
};

inline std::vector<NaxpEntry> load_naxp(const fs::path& pack_path) {
    std::ifstream f(pack_path, std::ios::binary | std::ios::ate);
    if (!f) throw std::runtime_error("Cannot open pack file: " + pack_path.string());
    auto sz = static_cast<size_t>(f.tellg());
    if (sz < 12) throw std::runtime_error("Pack file too small: " + pack_path.string());
    f.seekg(0);
    std::vector<uint8_t> data(sz);
    f.read(reinterpret_cast<char*>(data.data()), static_cast<std::streamsize>(sz));

    if (std::memcmp(data.data(), "NAXOBP01", 8) != 0) {
        throw std::runtime_error("Invalid NAXOBP01 header in " + pack_path.string());
    }
    uint32_t count = read_u32_le(data.data() + 8);
    if (static_cast<uint64_t>(count) * 78ULL > static_cast<uint64_t>(sz - 12)) {
        throw std::runtime_error("Pack entry count exceeds file size: " + pack_path.string());
    }
    size_t off = 12;
    std::vector<NaxpEntry> out;
    out.reserve(count);
    for (uint32_t i = 0; i < count; ++i) {
        if (off + 2 > sz) throw std::runtime_error("Pack truncated at path length");
        uint16_t plen = read_u16_le(data.data() + off);
        off += 2;
        if (off + plen + 8 + 64 + 4 > sz) throw std::runtime_error("Pack truncated at entry header");
        NaxpEntry e;
        e.vfs_path.assign(reinterpret_cast<const char*>(data.data() + off), plen);
        off += plen;
        e.flags = read_u32_le(data.data() + off);
        e.raw_size = read_u32_le(data.data() + off + 4);
        off += 8;
        std::memcpy(e.vanilla_sha256.data(), data.data() + off, 32);
        off += 32;
        std::memcpy(e.patched_sha256.data(), data.data() + off, 32);
        off += 32;
        uint32_t zlen = read_u32_le(data.data() + off);
        off += 4;
        if (off + zlen > sz) throw std::runtime_error("Pack truncated at zdelta payload");
        e.zdelta.assign(data.data() + off, data.data() + off + zlen);
        off += zlen;
        out.push_back(std::move(e));
    }
    if (off != sz) {
        throw std::runtime_error("Trailing bytes in pack file: " + pack_path.string());
    }
    return out;
}

inline uint32_t peek_naxp_count(const fs::path& pack_path) {
    std::ifstream f(pack_path, std::ios::binary);
    if (!f) return 0;
    uint8_t hdr[12];
    f.read(reinterpret_cast<char*>(hdr), 12);
    if (f.gcount() != 12 || std::memcmp(hdr, "NAXOBP01", 8) != 0) return 0;
    return read_u32_le(hdr + 8);
}

inline std::vector<uint8_t> apply_naxp_entry(const NaxpEntry& entry, const std::vector<uint8_t>& vanilla) {
    if (vanilla.size() != entry.raw_size) {
        throw std::runtime_error(
            "Vanilla size mismatch for " + entry.vfs_path + " (expected " +
            std::to_string(entry.raw_size) + ", got " + std::to_string(vanilla.size()) + ")");
    }
    auto vsha = sha256_raw(vanilla.data(), vanilla.size());
    if (vsha != entry.vanilla_sha256) {
        throw std::runtime_error(
            "Vanilla SHA-256 mismatch for " + entry.vfs_path +
            " (game file was updated or modified by another mod)");
    }
    auto delta = inflate_zlib(entry.zdelta.data(), entry.zdelta.size(), entry.raw_size);
    if (delta.size() != entry.raw_size) {
        throw std::runtime_error("Decompressed delta size mismatch for " + entry.vfs_path);
    }
    std::vector<uint8_t> patched(entry.raw_size);
    for (size_t i = 0; i < entry.raw_size; ++i) {
        patched[i] = vanilla[i] ^ delta[i];
    }
    auto psha = sha256_raw(patched.data(), patched.size());
    if (psha != entry.patched_sha256) {
        throw std::runtime_error("Patched SHA-256 verification failed for " + entry.vfs_path);
    }
    return patched;
}

struct StateEntry {
    std::string vfs_path;
    uint32_t paz_id = 0;
    uint32_t paz_offset = 0;
    uint32_t size = 0;
    uint64_t backup_offset = 0;
    std::string vanilla_sha256;
    std::string patched_sha256;
};

struct PatchState {
    std::string mode = "inplace";
    std::string pamt_sha256;
    std::vector<StateEntry> entries;
};

// Minimal JSON string-escaping helper for writing nax_beauty_state.json.
inline std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 4);
    for (char c : s) {
        if (c == '\\') out += "\\\\";
        else if (c == '"') out += "\\\"";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else out.push_back(c);
    }
    return out;
}

// Strict parser for our nax_beauty_state.json format (compatible with src/patcher.py).
inline PatchState parse_state_json(const fs::path& state_path) {
    std::ifstream f(state_path, std::ios::binary);
    if (!f) throw std::runtime_error("Cannot open state file: " + state_path.string());
    std::string s((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());

    size_t pos = 0;
    auto skip_ws = [&]() {
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t' || s[pos] == '\r' || s[pos] == '\n')) pos++;
    };
    auto parse_string = [&]() -> std::string {
        skip_ws();
        if (pos >= s.size() || s[pos] != '"') throw std::runtime_error("JSON expected '\"'");
        pos++;
        std::string out;
        while (pos < s.size() && s[pos] != '"') {
            if (s[pos] == '\\' && pos + 1 < s.size()) {
                pos++;
                char esc = s[pos++];
                if (esc == 'n') out.push_back('\n');
                else if (esc == 'r') out.push_back('\r');
                else if (esc == 't') out.push_back('\t');
                else out.push_back(esc);
            } else {
                out.push_back(s[pos++]);
            }
        }
        if (pos >= s.size() || s[pos] != '"') throw std::runtime_error("JSON unterminated string");
        pos++;
        return out;
    };
    auto parse_string_or_null = [&]() -> std::string {
        skip_ws();
        if (pos + 4 <= s.size() && s.compare(pos, 4, "null") == 0) {
            pos += 4;
            return "";
        }
        return parse_string();
    };
    auto parse_uint = [&]() -> uint64_t {
        skip_ws();
        if (pos >= s.size() || !std::isdigit(static_cast<unsigned char>(s[pos]))) {
            throw std::runtime_error("JSON expected number");
        }
        uint64_t v = 0;
        while (pos < s.size() && std::isdigit(static_cast<unsigned char>(s[pos]))) {
            v = v * 10 + static_cast<uint64_t>(s[pos++] - '0');
        }
        return v;
    };
    std::function<void()> skip_value = [&]() {
        skip_ws();
        if (pos >= s.size()) throw std::runtime_error("JSON unexpected EOF");
        char c = s[pos];
        if (c == '"') {
            (void)parse_string();
        } else if (c == '{') {
            pos++;
            skip_ws();
            if (pos < s.size() && s[pos] == '}') { pos++; return; }
            for (;;) {
                (void)parse_string();
                skip_ws();
                if (pos >= s.size() || s[pos] != ':') throw std::runtime_error("JSON expected ':'");
                pos++;
                skip_value();
                skip_ws();
                if (pos < s.size() && s[pos] == ',') { pos++; continue; }
                if (pos < s.size() && s[pos] == '}') { pos++; return; }
                throw std::runtime_error("JSON expected ',' or '}'");
            }
        } else if (c == '[') {
            pos++;
            skip_ws();
            if (pos < s.size() && s[pos] == ']') { pos++; return; }
            for (;;) {
                skip_value();
                skip_ws();
                if (pos < s.size() && s[pos] == ',') { pos++; continue; }
                if (pos < s.size() && s[pos] == ']') { pos++; return; }
                throw std::runtime_error("JSON expected ',' or ']'");
            }
        } else {
            while (pos < s.size() && s[pos] != ',' && s[pos] != '}' && s[pos] != ']' &&
                   s[pos] != ' ' && s[pos] != '\n' && s[pos] != '\r' && s[pos] != '\t') {
                pos++;
            }
        }
    };

    PatchState st;
    skip_ws();
    if (pos >= s.size() || s[pos] != '{') throw std::runtime_error("JSON root must be object");
    pos++;
    skip_ws();
    while (pos < s.size() && s[pos] != '}') {
        std::string key = parse_string();
        skip_ws();
        if (pos >= s.size() || s[pos] != ':') throw std::runtime_error("JSON expected ':'");
        pos++;
        skip_ws();
        if (key == "mode") {
            st.mode = parse_string_or_null();
        } else if (key == "pamt_sha256") {
            st.pamt_sha256 = parse_string_or_null();
        } else if (key == "entries") {
            if (pos >= s.size() || s[pos] != '[') throw std::runtime_error("JSON expected '[' for entries");
            pos++;
            skip_ws();
            while (pos < s.size() && s[pos] != ']') {
                if (s[pos] != '{') throw std::runtime_error("JSON expected '{' for entry");
                pos++;
                StateEntry ent;
                skip_ws();
                while (pos < s.size() && s[pos] != '}') {
                    std::string ek = parse_string();
                    skip_ws();
                    if (pos >= s.size() || s[pos] != ':') throw std::runtime_error("JSON expected ':'");
                    pos++;
                    skip_ws();
                    if (ek == "vfs_path") ent.vfs_path = parse_string();
                    else if (ek == "paz_id") ent.paz_id = static_cast<uint32_t>(parse_uint());
                    else if (ek == "paz_offset") ent.paz_offset = static_cast<uint32_t>(parse_uint());
                    else if (ek == "size") ent.size = static_cast<uint32_t>(parse_uint());
                    else if (ek == "backup_offset") ent.backup_offset = parse_uint();
                    else if (ek == "vanilla_sha256") ent.vanilla_sha256 = parse_string_or_null();
                    else if (ek == "patched_sha256") ent.patched_sha256 = parse_string_or_null();
                    else skip_value();
                    skip_ws();
                    if (pos < s.size() && s[pos] == ',') { pos++; skip_ws(); }
                }
                if (pos >= s.size() || s[pos] != '}') throw std::runtime_error("JSON expected '}'");
                pos++;
                st.entries.push_back(std::move(ent));
                skip_ws();
                if (pos < s.size() && s[pos] == ',') { pos++; skip_ws(); }
            }
            if (pos >= s.size() || s[pos] != ']') throw std::runtime_error("JSON expected ']'");
            pos++;
        } else {
            skip_value();
        }
        skip_ws();
        if (pos < s.size() && s[pos] == ',') { pos++; skip_ws(); }
    }
    return st;
}

inline void write_state_json_atomic(const fs::path& state_path, const PatchState& st) {
    fs::path tmp = state_path;
    tmp += ".tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        if (!f) throw std::runtime_error("Cannot write state file: " + tmp.string());
        f << "{\n";
        f << "  \"mode\": \"" << json_escape(st.mode) << "\",\n";
        f << "  \"pamt_sha256\": \"" << json_escape(st.pamt_sha256) << "\",\n";
        f << "  \"patched_count\": " << st.entries.size() << ",\n";
        f << "  \"entries\": [\n";
        for (size_t i = 0; i < st.entries.size(); ++i) {
            const auto& e = st.entries[i];
            f << "    {\n";
            f << "      \"vfs_path\": \"" << json_escape(e.vfs_path) << "\",\n";
            f << "      \"paz_id\": " << e.paz_id << ",\n";
            f << "      \"paz_offset\": " << e.paz_offset << ",\n";
            f << "      \"size\": " << e.size << ",\n";
            f << "      \"backup_offset\": " << e.backup_offset << ",\n";
            f << "      \"vanilla_sha256\": \"" << json_escape(e.vanilla_sha256) << "\",\n";
            f << "      \"patched_sha256\": \"" << json_escape(e.patched_sha256) << "\"\n";
            f << "    }" << (i + 1 < st.entries.size() ? "," : "") << "\n";
        }
        f << "  ]\n";
        f << "}\n";
        f.flush();
        if (!f) throw std::runtime_error("Failed writing temporary state file");
    }
    if (!MoveFileExW(tmp.c_str(), state_path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        throw std::runtime_error("Failed replacing state file atomically");
    }
}

struct InspectResult {
    std::string status;  // not_installed, installed, partial, reverted_vanilla, stale_game_update, stale_corrupt
    size_t patched_count = 0;
    size_t active_count = 0;
    size_t vanilla_count = 0;
    std::string reason;
};

inline void cleanup_stale_state(const fs::path& group_dir) {
    std::error_code ec;
    fs::remove(group_dir / kStateJsonName, ec);
    fs::remove(group_dir / kBackupBinName, ec);
}

inline InspectResult inspect_patch_state(const fs::path& group_dir, bool check_hashes = true) {
    fs::path pamt_path = group_dir / "0.pamt";
    fs::path state_path = group_dir / kStateJsonName;
    fs::path backup_path = group_dir / kBackupBinName;

    bool has_state = fs::is_regular_file(state_path);
    bool has_backup = fs::is_regular_file(backup_path);
    if (!has_state && !has_backup) {
        return {"not_installed", 0, 0, 0, "Not installed (vanilla)."};
    }
    if (!has_state || !has_backup) {
        return {"stale_corrupt", 0, 0, 0, "Incomplete backup or state files."};
    }
    if (!fs::is_regular_file(pamt_path)) {
        return {"stale_corrupt", 0, 0, 0, "0.pamt not found in 0009 folder."};
    }

    PatchState st;
    try {
        st = parse_state_json(state_path);
    } catch (const std::exception& ex) {
        return {"stale_corrupt", 0, 0, 0, std::string("State file unreadable: ") + ex.what()};
    }

    std::string cur_pamt_sha = sha256_file_hex(pamt_path);
    fs::path pamt_bak_path = group_dir / "0.pamt.nax_beauty_bak";
    fs::path append_state_path = group_dir / "nax_beauty_append_state.json";
    bool own_append_active = false;
    if (fs::is_regular_file(pamt_bak_path) && fs::is_regular_file(append_state_path)) {
        try {
            std::ifstream asf(append_state_path, std::ios::binary);
            std::string astr((std::istreambuf_iterator<char>(asf)), std::istreambuf_iterator<char>());
            if (astr.find(cur_pamt_sha) != std::string::npos &&
                (st.pamt_sha256.empty() || astr.find(st.pamt_sha256) != std::string::npos)) {
                own_append_active = true;
            }
        } catch (...) {
        }
    }
    if (!st.pamt_sha256.empty() && st.pamt_sha256 != cur_pamt_sha && !own_append_active) {
        return {"stale_game_update", st.entries.size(), 0, 0, "0.pamt changed since install (game updated)."};
    }

    PamtArchive arc = PamtArchive::load(own_append_active ? pamt_bak_path : pamt_path);
    size_t moved = 0;
    for (const auto& e : st.entries) {
        const auto* fe = arc.find(e.vfs_path);
        if (!fe || fe->paz_id != e.paz_id || fe->paz_offset != e.paz_offset || fe->compressed_size != e.size) {
            moved++;
        }
    }
    if (moved > 0) {
        return {
            "stale_game_update",
            st.entries.size(),
            0,
            0,
            std::to_string(moved) + "/" + std::to_string(st.entries.size()) +
                " entries moved in 0.pamt (game updated)."
        };
    }

    if (!check_hashes) {
        return {"installed", st.entries.size(), st.entries.size(), 0, "State matches 0.pamt layout."};
    }

    size_t active = 0, vanilla = 0, other = 0;
    std::map<uint32_t, std::vector<const StateEntry*>> by_paz;
    for (const auto& e : st.entries) by_paz[e.paz_id].push_back(&e);

    for (const auto& [paz_id, items] : by_paz) {
        fs::path paz_path = group_dir / (std::to_string(paz_id) + ".paz");
        std::ifstream pf(paz_path, std::ios::binary);
        if (!pf) {
            other += items.size();
            continue;
        }
        for (const auto* item : items) {
            std::vector<uint8_t> buf(item->size);
            pf.seekg(item->paz_offset);
            pf.read(reinterpret_cast<char*>(buf.data()), item->size);
            if (static_cast<uint32_t>(pf.gcount()) != item->size) {
                other++;
                continue;
            }
            std::string cur_sha = sha256_hex(buf);
            if (!item->patched_sha256.empty() && cur_sha == item->patched_sha256) {
                active++;
            } else if (cur_sha == item->vanilla_sha256) {
                vanilla++;
            } else if (item->patched_sha256.empty()) {
                active++;
            } else {
                other++;
            }
        }
    }

    if (!st.entries.empty() && active == st.entries.size()) {
        return {"installed", st.entries.size(), active, 0, "All " + std::to_string(active) + " patched assets are active."};
    }
    if (!st.entries.empty() && vanilla == st.entries.size()) {
        return {"reverted_vanilla", st.entries.size(), 0, vanilla, "All tracked slots hold vanilla bytes (reverted by game update or Steam verify)."};
    }
    return {
        "partial",
        st.entries.size(),
        active,
        vanilla,
        "Active: " + std::to_string(active) + ", vanilla: " + std::to_string(vanilla) +
            ", other: " + std::to_string(other) + " / " + std::to_string(st.entries.size()) + "."
    };
}

using ProgressCallback = std::function<void(int percent, const std::string& message)>;

struct InstallSummary {
    size_t installed = 0;
    size_t skipped_conflicts = 0;
    std::vector<std::string> skipped_paths;
};

inline InstallSummary install_packs(
    const fs::path& game_dir,
    const std::vector<fs::path>& pack_paths,
    const ProgressCallback& progress = nullptr,
    bool skip_conflicts = false
) {
    auto report = [&](int pct, const std::string& msg) {
        if (progress) progress(pct, msg);
    };

    fs::path group_dir = game_dir / "0009";
    fs::path pamt_path = group_dir / "0.pamt";
    if (!fs::is_regular_file(pamt_path)) {
        throw std::runtime_error("Invalid Crimson Desert folder: 0009\\0.pamt not found.");
    }
    if (pack_paths.empty()) {
        throw std::runtime_error("No mod packs selected.");
    }

    report(2, "Checking existing installation state...");
    auto prior = inspect_patch_state(group_dir, true);
    bool stale_prior = (prior.status == "stale_game_update" || prior.status == "stale_corrupt" || prior.status == "reverted_vanilla");

    report(6, "Reading 0009\\0.pamt archive manifest...");
    std::string pamt_sha = sha256_file_hex(pamt_path);
    PamtArchive arc = PamtArchive::load(pamt_path);

    report(10, "Loading selected delta packs...");
    std::vector<NaxpEntry> all_entries;
    std::unordered_set<std::string> seen_paths;
    for (const auto& pp : pack_paths) {
        auto ents = load_naxp(pp);
        for (auto& e : ents) {
            std::string kl = to_lower_ascii(e.vfs_path);
            if (seen_paths.insert(kl).second) {
                all_entries.push_back(std::move(e));
            }
        }
    }
    if (all_entries.empty()) {
        throw std::runtime_error("Selected packs contain zero entries.");
    }

    // Load existing backup index (if reinstalling or adding packs on a valid active install)
    fs::path state_path = group_dir / kStateJsonName;
    fs::path backup_path = group_dir / kBackupBinName;
    std::unordered_map<std::string, StateEntry> existing_by_path;
    std::vector<StateEntry> state_entries;
    bool had_existing_state = !stale_prior && fs::is_regular_file(state_path) && fs::is_regular_file(backup_path);
    if (had_existing_state) {
        auto prev = parse_state_json(state_path);
        for (auto& item : prev.entries) {
            existing_by_path[to_lower_ascii(item.vfs_path)] = item;
            state_entries.push_back(std::move(item));
        }
    }

    // Pre-flight: resolve every VFS path and check target .paz files are writable (game closed)
    struct ResolvedJob {
        const NaxpEntry* naxp;
        const PamtFileEntry* fe;
    };
    std::vector<ResolvedJob> jobs;
    jobs.reserve(all_entries.size());
    std::unordered_set<uint16_t> target_paz_ids;
    std::vector<std::string> skipped_paths;
    for (const auto& ne : all_entries) {
        const auto* fe = arc.find(ne.vfs_path);
        if (!fe) {
            if (skip_conflicts) {
                skipped_paths.push_back(ne.vfs_path);
                continue;
            }
            throw std::runtime_error("Target VFS path not found in 0.pamt: " + ne.vfs_path);
        }
        if (fe->compressed_size != ne.raw_size) {
            if (skip_conflicts) {
                skipped_paths.push_back(ne.vfs_path);
                continue;
            }
            throw std::runtime_error(
                "Size mismatch in 0.pamt for " + ne.vfs_path + " (expected " +
                std::to_string(ne.raw_size) + ", found " + std::to_string(fe->compressed_size) +
                "). Crimson Desert may have updated.");
        }
        jobs.push_back({&ne, fe});
        target_paz_ids.insert(fe->paz_id);
    }
    if (jobs.empty()) {
        throw std::runtime_error("No compatible entries found in 0.pamt. Crimson Desert may have updated.");
    }

    report(14, "Verifying .paz archives are writable (game must be closed)...");
    for (uint16_t pid : target_paz_ids) {
        fs::path paz_path = group_dir / (std::to_string(pid) + ".paz");
        std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
        if (!pf) {
            throw std::runtime_error(
                "Cannot write to " + paz_path.string() +
                ". Close Crimson Desert completely before installing.");
        }
    }

    // Read vanilla bytes (from backup if already installed, else from .paz), apply XOR delta, verify SHA-256
    struct PreparedWrite {
        uint16_t paz_id;
        uint32_t paz_offset;
        uint32_t size;
        std::string vfs_path;
        std::vector<uint8_t> vanilla_bytes;
        std::vector<uint8_t> current_disk_bytes;
        std::vector<uint8_t> patched_bytes;
        std::string vanilla_sha;
        std::string patched_sha;
    };
    std::vector<PreparedWrite> prepared;
    prepared.reserve(jobs.size());

    std::ifstream existing_bak;
    if (had_existing_state) {
        existing_bak.open(backup_path, std::ios::binary);
    }

    // Group reads by paz_id for speed
    std::map<uint16_t, std::vector<size_t>> read_by_paz;
    for (size_t i = 0; i < jobs.size(); ++i) read_by_paz[jobs[i].fe->paz_id].push_back(i);

    std::vector<std::vector<uint8_t>> disk_bytes(jobs.size());
    for (const auto& [pid, idxs] : read_by_paz) {
        fs::path paz_path = group_dir / (std::to_string(pid) + ".paz");
        std::ifstream pf(paz_path, std::ios::binary);
        if (!pf) throw std::runtime_error("Cannot read " + paz_path.string());
        for (size_t idx : idxs) {
            const auto* fe = jobs[idx].fe;
            disk_bytes[idx].resize(fe->compressed_size);
            pf.seekg(fe->paz_offset);
            pf.read(reinterpret_cast<char*>(disk_bytes[idx].data()), fe->compressed_size);
            if (static_cast<uint32_t>(pf.gcount()) != fe->compressed_size) {
                throw std::runtime_error("Short read from " + paz_path.string());
            }
        }
    }

    for (size_t i = 0; i < jobs.size(); ++i) {
        if (i % 15 == 0 || i + 1 == jobs.size()) {
            int pct = 18 + static_cast<int>((i + 1) * 58 / jobs.size());
            report(pct, "Decompressing & verifying asset " + std::to_string(i + 1) + "/" + std::to_string(jobs.size()) + "...");
        }
        const auto* ne = jobs[i].naxp;
        const auto* fe = jobs[i].fe;
        std::string kl = to_lower_ascii(ne->vfs_path);

        std::vector<uint8_t> vanilla;
        auto eit = existing_by_path.find(kl);
        if (eit != existing_by_path.end() && existing_bak.is_open()) {
            std::string disk_sha = sha256_hex(disk_bytes[i]);
            bool disk_known = (disk_sha == eit->second.vanilla_sha256) ||
                              (!eit->second.patched_sha256.empty() && disk_sha == eit->second.patched_sha256);
            if (!disk_known) {
                if (skip_conflicts) {
                    skipped_paths.push_back(ne->vfs_path);
                    continue;
                }
                throw std::runtime_error(
                    "Unexpected on-disk bytes for " + ne->vfs_path +
                    " (modified externally by another mod or game update).");
            }
            vanilla.resize(eit->second.size);
            existing_bak.seekg(static_cast<std::streamoff>(eit->second.backup_offset));
            existing_bak.read(reinterpret_cast<char*>(vanilla.data()), eit->second.size);
            if (static_cast<uint32_t>(existing_bak.gcount()) != eit->second.size ||
                sha256_hex(vanilla) != eit->second.vanilla_sha256) {
                throw std::runtime_error("Existing backup corrupted for " + ne->vfs_path);
            }
        } else {
            vanilla = disk_bytes[i];
        }

        std::vector<uint8_t> patched;
        try {
            patched = apply_naxp_entry(*ne, vanilla);
        } catch (const std::exception&) {
            if (skip_conflicts) {
                skipped_paths.push_back(ne->vfs_path);
                continue;
            }
            throw;
        }
        PreparedWrite pw;
        pw.paz_id = fe->paz_id;
        pw.paz_offset = fe->paz_offset;
        pw.size = fe->compressed_size;
        pw.vfs_path = fe->full_path;
        pw.vanilla_sha = bytes_to_hex(ne->vanilla_sha256.data(), 32);
        pw.patched_sha = bytes_to_hex(ne->patched_sha256.data(), 32);
        pw.vanilla_bytes = std::move(vanilla);
        pw.current_disk_bytes = std::move(disk_bytes[i]);
        pw.patched_bytes = std::move(patched);
        prepared.push_back(std::move(pw));
    }
    if (existing_bak.is_open()) existing_bak.close();
    if (prepared.empty()) {
        throw std::runtime_error(
            "All selected files mismatched vanilla SHA-256 (" + std::to_string(skipped_paths.size()) +
            " skipped). Verify game files in Steam or check for a game update.");
    }
    if (!skipped_paths.empty()) {
        report(76, "Skipped " + std::to_string(skipped_paths.size()) +
                       " file(s) already modified by another mod (compatibility mode).");
    }

    if (stale_prior) {
        report(77, "Discarding verified stale backup state (" + prior.reason + ")...");
        cleanup_stale_state(group_dir);
    }

    // Append new vanilla slices to nax_beauty_backup.bin
    report(78, "Saving pristine vanilla undo backup...");
    {
        std::ofstream bf;
        if (had_existing_state) {
            bf.open(backup_path, std::ios::binary | std::ios::app);
        } else {
            bf.open(backup_path, std::ios::binary | std::ios::trunc);
        }
        if (!bf) throw std::runtime_error("Cannot open backup file for writing: " + backup_path.string());
        bf.seekp(0, std::ios::end);
        uint64_t bak_off = static_cast<uint64_t>(bf.tellp());

        for (const auto& pw : prepared) {
            std::string kl = to_lower_ascii(pw.vfs_path);
            auto eit = existing_by_path.find(kl);
            if (eit == existing_by_path.end()) {
                bf.write(reinterpret_cast<const char*>(pw.vanilla_bytes.data()), pw.size);
                if (!bf) throw std::runtime_error("Failed writing vanilla backup data");
                StateEntry se;
                se.vfs_path = pw.vfs_path;
                se.paz_id = pw.paz_id;
                se.paz_offset = pw.paz_offset;
                se.size = pw.size;
                se.backup_offset = bak_off;
                se.vanilla_sha256 = pw.vanilla_sha;
                se.patched_sha256 = pw.patched_sha;
                existing_by_path[kl] = se;
                state_entries.push_back(std::move(se));
                bak_off += pw.size;
            } else {
                for (auto& se : state_entries) {
                    if (to_lower_ascii(se.vfs_path) == kl) {
                        se.patched_sha256 = pw.patched_sha;
                        break;
                    }
                }
            }
        }
        bf.flush();
        if (!bf) throw std::runtime_error("Failed flushing vanilla backup file");
    }

    // Write patched slices in-place with automatic rollback on any error
    report(84, "Applying exact-size in-place patches to 0009\\*.paz (0.pamt untouched)...");
    std::vector<size_t> written_indices;
    try {
        std::map<uint16_t, std::vector<size_t>> write_by_paz;
        for (size_t i = 0; i < prepared.size(); ++i) write_by_paz[prepared[i].paz_id].push_back(i);

        size_t done = 0;
        for (const auto& [pid, idxs] : write_by_paz) {
            fs::path paz_path = group_dir / (std::to_string(pid) + ".paz");
            std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
            if (!pf) throw std::runtime_error("Cannot open " + paz_path.string() + " for writing");
            for (size_t idx : idxs) {
                const auto& pw = prepared[idx];
                written_indices.push_back(idx);
                pf.seekp(pw.paz_offset);
                pf.write(reinterpret_cast<const char*>(pw.patched_bytes.data()), pw.size);
                if (!pf) throw std::runtime_error("Write failed in " + paz_path.string());
                done++;
            }
            pf.flush();
            if (!pf) throw std::runtime_error("Flush failed in " + paz_path.string());
            int pct = 84 + static_cast<int>(done * 14 / prepared.size());
            report(pct, "Patched " + std::to_string(done) + "/" + std::to_string(prepared.size()) + " assets...");
        }

        PatchState final_state;
        final_state.mode = "inplace";
        final_state.pamt_sha256 = pamt_sha;
        final_state.entries = std::move(state_entries);
        write_state_json_atomic(state_path, final_state);
    } catch (...) {
        for (size_t idx : written_indices) {
            const auto& pw = prepared[idx];
            fs::path paz_path = group_dir / (std::to_string(pw.paz_id) + ".paz");
            std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
            if (pf) {
                pf.seekp(pw.paz_offset);
                pf.write(reinterpret_cast<const char*>(pw.current_disk_bytes.data()), pw.size);
            }
        }
        if (!had_existing_state) {
            std::error_code ec;
            fs::remove(backup_path, ec);
        }
        throw;
    }

    std::string done_msg = "Installed " + std::to_string(prepared.size()) + " assets cleanly. 0.pamt untouched.";
    if (!skipped_paths.empty()) {
        done_msg += " (" + std::to_string(skipped_paths.size()) + " conflicting file(s) skipped.)";
    }
    report(100, done_msg);
    return InstallSummary{prepared.size(), skipped_paths.size(), std::move(skipped_paths)};
}

inline bool uninstall_all(const fs::path& game_dir, const ProgressCallback& progress = nullptr) {
    auto report = [&](int pct, const std::string& msg) {
        if (progress) progress(pct, msg);
    };

    fs::path group_dir = game_dir / "0009";
    if (!fs::is_regular_file(group_dir / "0.pamt")) {
        throw std::runtime_error("Invalid Crimson Desert folder: 0009\\0.pamt not found.");
    }

    report(5, "Inspecting installation state...");
    auto info = inspect_patch_state(group_dir, true);
    if (info.status == "not_installed") {
        report(100, "Nax-SpouseBeauty is not installed (already vanilla).");
        return false;
    }
    if (info.status == "stale_game_update" || info.status == "stale_corrupt") {
        cleanup_stale_state(group_dir);
        report(100, "Game update detected (" + info.reason + "). Removed stale backup without modifying game files.");
        return false;
    }
    if (info.status == "reverted_vanilla") {
        cleanup_stale_state(group_dir);
        report(100, "Game files are already vanilla. Cleaned up backup files.");
        return true;
    }

    fs::path state_path = group_dir / kStateJsonName;
    fs::path backup_path = group_dir / kBackupBinName;
    PatchState st = parse_state_json(state_path);

    report(15, "Verifying vanilla backup integrity before restoring...");
    std::ifstream bf(backup_path, std::ios::binary);
    if (!bf) throw std::runtime_error("Cannot open vanilla backup file: " + backup_path.string());

    std::map<uint32_t, std::vector<const StateEntry*>> by_paz;
    for (const auto& e : st.entries) by_paz[e.paz_id].push_back(&e);

    // Pre-flight writability check
    for (const auto& [pid, _] : by_paz) {
        fs::path paz_path = group_dir / (std::to_string(pid) + ".paz");
        std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
        if (!pf) {
            throw std::runtime_error(
                "Cannot write to " + paz_path.string() +
                ". Close Crimson Desert completely before uninstalling.");
        }
    }

    // Verify every backup slice SHA-256 first
    for (size_t i = 0; i < st.entries.size(); ++i) {
        const auto& e = st.entries[i];
        std::vector<uint8_t> buf(e.size);
        bf.seekg(static_cast<std::streamoff>(e.backup_offset));
        bf.read(reinterpret_cast<char*>(buf.data()), e.size);
        if (static_cast<uint32_t>(bf.gcount()) != e.size || sha256_hex(buf) != e.vanilla_sha256) {
            throw std::runtime_error("Backup checksum mismatch for " + e.vfs_path + "; aborting restore.");
        }
    }

    report(45, "Restoring exact vanilla bytes to 0009\\*.paz...");
    struct RestoreSnapshot {
        uint32_t paz_id;
        uint32_t paz_offset;
        std::vector<uint8_t> prev_bytes;
    };
    std::vector<RestoreSnapshot> snapshots;
    try {
        size_t done = 0;
        for (const auto& [pid, items] : by_paz) {
            fs::path paz_path = group_dir / (std::to_string(pid) + ".paz");
            std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
            if (!pf) throw std::runtime_error("Cannot open " + paz_path.string() + " for restoring");
            for (const auto* item : items) {
                std::vector<uint8_t> prev(item->size);
                pf.seekg(item->paz_offset);
                pf.read(reinterpret_cast<char*>(prev.data()), item->size);
                if (static_cast<uint32_t>(pf.gcount()) != item->size) {
                    throw std::runtime_error("Short read before restoring " + paz_path.string());
                }
                snapshots.push_back({pid, item->paz_offset, std::move(prev)});

                std::vector<uint8_t> buf(item->size);
                bf.seekg(static_cast<std::streamoff>(item->backup_offset));
                bf.read(reinterpret_cast<char*>(buf.data()), item->size);
                pf.seekp(item->paz_offset);
                pf.write(reinterpret_cast<const char*>(buf.data()), item->size);
                if (!pf) throw std::runtime_error("Failed restoring bytes in " + paz_path.string());
                done++;
            }
            pf.flush();
            if (!pf) throw std::runtime_error("Failed flushing restored bytes in " + paz_path.string());
            int pct = 45 + static_cast<int>(done * 50 / st.entries.size());
            report(pct, "Restored " + std::to_string(done) + "/" + std::to_string(st.entries.size()) + " vanilla assets...");
        }
    } catch (...) {
        for (const auto& snap : snapshots) {
            fs::path paz_path = group_dir / (std::to_string(snap.paz_id) + ".paz");
            std::fstream pf(paz_path, std::ios::binary | std::ios::in | std::ios::out);
            if (pf) {
                pf.seekp(snap.paz_offset);
                pf.write(reinterpret_cast<const char*>(snap.prev_bytes.data()), snap.prev_bytes.size());
                pf.flush();
            }
        }
        throw;
    }
    bf.close();

    cleanup_stale_state(group_dir);
    report(100, "Uninstalled cleanly. Exact byte-for-byte vanilla files restored.");
    return true;
}

inline std::wstring detect_crimson_desert_dir() {
    auto is_valid_game_dir = [](const fs::path& p) {
        std::error_code ec;
        return fs::is_regular_file(p / "0009" / "0.pamt", ec);
    };

    std::vector<fs::path> steam_roots;
    // 1. Read SteamPath from HKCU\Software\Valve\Steam
    HKEY hKey = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\Valve\\Steam", 0, KEY_READ, &hKey) == ERROR_SUCCESS) {
        wchar_t buf[MAX_PATH * 2]{};
        DWORD sz = sizeof(buf) - sizeof(wchar_t);
        if (RegQueryValueExW(hKey, L"SteamPath", nullptr, nullptr, reinterpret_cast<LPBYTE>(buf), &sz) == ERROR_SUCCESS) {
            steam_roots.emplace_back(buf);
        }
        RegCloseKey(hKey);
    }

    // 2. Parse libraryfolders.vdf for additional Steam library roots
    std::vector<fs::path> all_libs = steam_roots;
    for (const auto& sr : steam_roots) {
        std::ifstream vdf(sr / "steamapps" / "libraryfolders.vdf");
        std::string line;
        while (std::getline(vdf, line)) {
            auto p = line.find("\"path\"");
            if (p == std::string::npos) continue;
            auto q1 = line.find('"', p + 6);
            if (q1 == std::string::npos) continue;
            auto q2 = line.find('"', q1 + 1);
            if (q2 == std::string::npos) continue;
            std::string raw_path = line.substr(q1 + 1, q2 - q1 - 1);
            std::string unescaped;
            for (size_t i = 0; i < raw_path.size(); ++i) {
                if (raw_path[i] == '\\' && i + 1 < raw_path.size() && raw_path[i + 1] == '\\') {
                    unescaped.push_back('\\');
                    i++;
                } else {
                    unescaped.push_back(raw_path[i]);
                }
            }
            int wn = MultiByteToWideChar(CP_UTF8, 0, unescaped.data(), static_cast<int>(unescaped.size()), nullptr, 0);
            if (wn > 0) {
                std::wstring wlib(wn, L'\0');
                MultiByteToWideChar(CP_UTF8, 0, unescaped.data(), static_cast<int>(unescaped.size()), wlib.data(), wn);
                all_libs.emplace_back(std::move(wlib));
            }
        }
    }

    for (const auto& lib : all_libs) {
        fs::path cand = lib / "steamapps" / "common" / "Crimson Desert";
        if (is_valid_game_dir(cand)) return cand.wstring();
    }

    // 3. Fallback scan common Steam paths across fixed drives
    for (wchar_t drive = L'C'; drive <= L'Z'; ++drive) {
        std::wstring root;
        root.push_back(drive);
        root += L":\\";
        if (GetDriveTypeW(root.c_str()) != DRIVE_FIXED) continue;
        const wchar_t* rels[] = {
            L"Steam\\steamapps\\common\\Crimson Desert",
            L"SteamLibrary\\steamapps\\common\\Crimson Desert",
            L"Program Files (x86)\\Steam\\steamapps\\common\\Crimson Desert",
            L"Games\\Steam\\steamapps\\common\\Crimson Desert",
        };
        for (const wchar_t* rel : rels) {
            fs::path cand = fs::path(root) / rel;
            if (is_valid_game_dir(cand)) return cand.wstring();
        }
    }
    return L"";
}

}  // namespace nax
