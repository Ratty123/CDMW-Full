#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstring>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>
#include "../../common/long_path.hpp"
#include "../../common/pamt_compact.hpp"

namespace fs = std::filesystem;

namespace {

constexpr int kProtocol = 1;
constexpr const char* kBackend = "cdmw_archive_accelerator_0.1";

std::string json_escape(const std::string& value) {
    std::string out;
    out.reserve(value.size() + 8);
    for (size_t index = 0; index < value.size();) {
        const auto lead = static_cast<unsigned char>(value[index]);
        if (lead >= 0x80) {
            // Recovered binary text is not necessarily UTF-8. Never publish
            // invalid JSON, but preserve every valid Unicode scalar verbatim.
            const size_t length = lead >= 0xC2 && lead <= 0xDF ? 2
                : lead >= 0xE0 && lead <= 0xEF ? 3
                : lead >= 0xF0 && lead <= 0xF4 ? 4 : 0;
            bool valid = length != 0 && length <= value.size() - index;
            for (size_t offset = 1; valid && offset < length; ++offset) {
                const auto byte = static_cast<unsigned char>(value[index + offset]);
                valid = byte >= 0x80 && byte <= 0xBF;
            }
            if (valid) {
                const auto second = static_cast<unsigned char>(value[index + 1]);
                valid = (lead != 0xE0 || second >= 0xA0) // no overlong encoding
                    && (lead != 0xED || second < 0xA0)   // no UTF-16 surrogate
                    && (lead != 0xF0 || second >= 0x90)
                    && (lead != 0xF4 || second <= 0x8F); // at most U+10FFFF
            }
            if (valid) {
                out.append(value, index, length);
                index += length;
            } else {
                out += "\\ufffd";
                ++index;
            }
            continue;
        }
        const char ch = value[index++];
        switch (ch) {
        case '\\': out += "\\\\"; break;
        case '"': out += "\\\""; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if (static_cast<unsigned char>(ch) < 0x20) out += ' ';
            else out += ch;
            break;
        }
    }
    return out;
}

// Python writes every job with ensure_ascii, so a letter outside ASCII in a
// path (the CDMW folder under a user name such as Jorg with an umlaut, or a
// Chinese one) arrives as a backslash-u escape. The readers below dropped the
// backslash and kept the letters "u00f6", so every job under such a folder
// looked for a file that does not exist.
void append_utf8(std::string& out, std::uint32_t codepoint) {
    if (codepoint < 0x80) {
        out.push_back(static_cast<char>(codepoint));
    } else if (codepoint < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (codepoint >> 6)));
        out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    } else if (codepoint < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (codepoint >> 12)));
        out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (codepoint >> 18)));
        out.push_back(static_cast<char>(0x80 | ((codepoint >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    }
}

bool read_hex4(const std::string& text, size_t at, std::uint32_t& value) {
    if (at + 4 > text.size()) return false;
    value = 0;
    for (size_t i = at; i < at + 4; ++i) {
        const char ch = text[i];
        value <<= 4;
        if (ch >= '0' && ch <= '9') value |= static_cast<std::uint32_t>(ch - '0');
        else if (ch >= 'a' && ch <= 'f') value |= static_cast<std::uint32_t>(ch - 'a' + 10);
        else if (ch >= 'A' && ch <= 'F') value |= static_cast<std::uint32_t>(ch - 'A' + 10);
        else return false;
    }
    return true;
}

// The text of a JSON string whose opening quote is at text[open]. Sets end to
// the closing quote, or to text.size() when the string is not closed.
std::string read_json_string(const std::string& text, size_t open, size_t& end) {
    std::string out;
    size_t i = open + 1;
    for (; i < text.size(); ++i) {
        const char ch = text[i];
        if (ch == '"') break;
        if (ch != '\\' || i + 1 >= text.size()) {
            out += ch;
            continue;
        }
        const char escaped = text[++i];
        switch (escaped) {
        case 'n': out += '\n'; break;
        case 'r': out += '\r'; break;
        case 't': out += '\t'; break;
        case 'b': out += '\b'; break;
        case 'f': out += '\f'; break;
        case 'u': {
            std::uint32_t codepoint = 0;
            if (!read_hex4(text, i + 1, codepoint)) {
                append_utf8(out, 0xFFFD);
                break;
            }
            i += 4;
            if (codepoint >= 0xD800 && codepoint <= 0xDBFF && i + 2 < text.size()
                && text[i + 1] == '\\' && text[i + 2] == 'u') {
                std::uint32_t low = 0;
                if (read_hex4(text, i + 3, low) && low >= 0xDC00 && low <= 0xDFFF) {
                    codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00);
                    i += 6;
                }
            }
            if (codepoint >= 0xD800 && codepoint <= 0xDFFF) codepoint = 0xFFFD;
            append_utf8(out, codepoint);
            break;
        }
        default: out += escaped; break;  // quote, backslash and slash
        }
    }
    end = i;
    return out;
}

// Paths in jobs and the entries TSV are UTF-8. fs::path(std::string) reads the
// ANSI code page on Windows, and path::string() converts back to it, throwing
// for a letter the code page lacks; both go through UTF-8 here instead.
fs::path utf8_path(const std::string& text) {
    return fs::u8path(text);
}

std::string utf8_text(const fs::path& path) {
    const auto text = path.u8string();
    return std::string(text.begin(), text.end());
}

std::string read_text(const fs::path& path) {
    std::ifstream in(cdmw::long_path(path), std::ios::binary);
    if (!in) throw std::runtime_error("could not open " + utf8_text(path));
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::vector<char> read_binary(const fs::path& path) {
    std::ifstream in(cdmw::long_path(path), std::ios::binary);
    if (!in) throw std::runtime_error("could not open " + utf8_text(path));
    return std::vector<char>((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

std::vector<char> read_binary_if_exists(const fs::path& path) {
    if (path.empty() || !fs::is_regular_file(cdmw::long_path(path))) return {};
    return read_binary(path);
}

void write_text(const fs::path& path, const std::string& text) {
    if (!path.parent_path().empty()) fs::create_directories(cdmw::long_path(path.parent_path()));
    std::ofstream out(cdmw::long_path(path), std::ios::binary | std::ios::trunc);
    if (!out) throw std::runtime_error("could not write " + utf8_text(path));
    out.write(text.data(), static_cast<std::streamsize>(text.size()));
}

std::string find_string_value(const std::string& json, const std::string& key) {
    const std::string needle = "\"" + key + "\"";
    size_t pos = json.find(needle);
    if (pos == std::string::npos) return {};
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return {};
    pos = json.find('"', pos + 1);
    if (pos == std::string::npos) return {};
    size_t end = 0;
    return read_json_string(json, pos, end);
}

bool find_bool_value(const std::string& json, const std::string& key, bool fallback = false) {
    const std::string needle = "\"" + key + "\"";
    size_t pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    ++pos;
    while (pos < json.size() && std::isspace(static_cast<unsigned char>(json[pos]))) ++pos;
    if (json.compare(pos, 4, "true") == 0) return true;
    if (json.compare(pos, 5, "false") == 0) return false;
    return fallback;
}

long long find_int_value(const std::string& json, const std::string& key, long long fallback = 0) {
    const std::string needle = "\"" + key + "\"";
    size_t pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    ++pos;
    while (pos < json.size() && std::isspace(static_cast<unsigned char>(json[pos]))) ++pos;
    bool neg = false;
    if (pos < json.size() && json[pos] == '-') {
        neg = true;
        ++pos;
    }
    long long value = 0;
    bool any = false;
    while (pos < json.size() && std::isdigit(static_cast<unsigned char>(json[pos]))) {
        any = true;
        value = value * 10 + (json[pos] - '0');
        ++pos;
    }
    return any ? (neg ? -value : value) : fallback;
}

std::string lower_copy(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return value;
}

std::string slash_copy(std::string value) {
    std::replace(value.begin(), value.end(), '\\', '/');
    return value;
}

std::string path_text(const fs::path& path) {
    return utf8_text(path);
}

std::uint32_t read_u32(const std::vector<char>& data, size_t offset) {
    if (offset + 4 > data.size()) throw std::runtime_error("u32 read outside buffer");
    const auto* p = reinterpret_cast<const unsigned char*>(data.data() + offset);
    return static_cast<std::uint32_t>(p[0] | (p[1] << 8) | (p[2] << 16) | (p[3] << 24));
}

std::uint16_t read_u16(const std::vector<char>& data, size_t offset) {
    if (offset + 2 > data.size()) throw std::runtime_error("u16 read outside buffer");
    const auto* p = reinterpret_cast<const unsigned char*>(data.data() + offset);
    return static_cast<std::uint16_t>(p[0] | (p[1] << 8));
}

std::uint32_t rot32(std::uint32_t value, int shift) {
    return (value << shift) | (value >> (32 - shift));
}

std::uint32_t hashlittle_bytes(const std::string& text, std::uint32_t initval = 0) {
    const auto* data = reinterpret_cast<const unsigned char*>(text.data());
    const size_t length = text.size();
    size_t remaining = length;
    std::uint32_t a = 0xDEADBEEF + static_cast<std::uint32_t>(length) + initval;
    std::uint32_t b = a;
    std::uint32_t c = a;
    size_t offset = 0;
    auto read_tail = [&](size_t pos) -> std::uint32_t {
        std::uint32_t value = 0;
        for (size_t i = 0; i < 4 && pos + i < length; ++i) value |= static_cast<std::uint32_t>(data[pos + i]) << (8 * i);
        return value;
    };
    while (remaining > 12) {
        a += read_tail(offset);
        b += read_tail(offset + 4);
        c += read_tail(offset + 8);
        a -= c; a ^= rot32(c, 4); c += b;
        b -= a; b ^= rot32(a, 6); a += c;
        c -= b; c ^= rot32(b, 8); b += a;
        a -= c; a ^= rot32(c, 16); c += b;
        b -= a; b ^= rot32(a, 19); a += c;
        c -= b; c ^= rot32(b, 4); b += a;
        offset += 12;
        remaining -= 12;
    }
    if (remaining >= 9) c += read_tail(offset + 8);
    if (remaining >= 5) b += read_tail(offset + 4);
    if (remaining >= 1) a += read_tail(offset);
    if (remaining == 0) return c;
    c = (c ^ b) - rot32(b, 14);
    a = (a ^ c) - rot32(c, 11);
    b = (b ^ a) - rot32(a, 25);
    c = (c ^ b) - rot32(b, 16);
    a = (a ^ c) - rot32(c, 4);
    b = (b ^ a) - rot32(a, 14);
    c = (c ^ b) - rot32(b, 24);
    return c;
}

// Streaming hashlittle over a whole file, the PA checksum the PAMT stores for each
// PAZ (seed 0xC5EDE, so a = b = c = length + 0xDEBA1DCD). Python computes this at
// about 6 MiB/s, which on a 174 MB archive is half a minute of held GIL per file;
// here it runs at memory speed in a process of its own.
std::uint32_t hashlittle_file(const fs::path& path, std::uint64_t& size_out) {
    std::ifstream in(cdmw::long_path(path), std::ios::binary);
    if (!in) throw std::runtime_error("could not open " + utf8_text(path));
    const std::uint64_t length = static_cast<std::uint64_t>(fs::file_size(cdmw::long_path(path)));
    size_out = length;
    std::uint32_t a = 0xDEADBEEFu + static_cast<std::uint32_t>(length) + 0x000C5EDEu;
    std::uint32_t b = a;
    std::uint32_t c = a;
    std::uint64_t remaining = length;
    std::vector<unsigned char> buffer(1u << 20);
    std::vector<unsigned char> carry;
    carry.reserve(buffer.size() + 24);
    auto read_u32_at = [](const unsigned char* p) -> std::uint32_t {
        return static_cast<std::uint32_t>(p[0]) | (static_cast<std::uint32_t>(p[1]) << 8)
             | (static_cast<std::uint32_t>(p[2]) << 16) | (static_cast<std::uint32_t>(p[3]) << 24);
    };
    auto mix_blocks = [&](const unsigned char* data, size_t blocks) {
        for (size_t i = 0; i < blocks; ++i) {
            const unsigned char* p = data + i * 12;
            a += read_u32_at(p);
            b += read_u32_at(p + 4);
            c += read_u32_at(p + 8);
            a -= c; a ^= rot32(c, 4); c += b;
            b -= a; b ^= rot32(a, 6); a += c;
            c -= b; c ^= rot32(b, 8); b += a;
            a -= c; a ^= rot32(c, 16); c += b;
            b -= a; b ^= rot32(a, 19); a += c;
            c -= b; c ^= rot32(b, 4); b += a;
        }
    };
    while (in) {
        in.read(reinterpret_cast<char*>(buffer.data()), static_cast<std::streamsize>(buffer.size()));
        const std::streamsize got = in.gcount();
        if (got <= 0) break;
        carry.insert(carry.end(), buffer.begin(), buffer.begin() + static_cast<size_t>(got));
        // leave at least 13 bytes behind: the loop runs while more than 12 remain, and
        // the last 1..12 bytes take the tail path below
        if (carry.size() > 12 + 12) {
            const size_t usable = carry.size() - 13;
            const size_t blocks = usable / 12;
            if (blocks > 0) {
                mix_blocks(carry.data(), blocks);
                remaining -= static_cast<std::uint64_t>(blocks) * 12;
                carry.erase(carry.begin(), carry.begin() + static_cast<std::ptrdiff_t>(blocks * 12));
            }
        }
    }
    size_t offset = 0;
    while (remaining > 12) {
        mix_blocks(carry.data() + offset, 1);
        offset += 12;
        remaining -= 12;
    }
    const unsigned char* tail = carry.data() + offset;
    const size_t tail_size = static_cast<size_t>(remaining);
    auto read_tail = [&](size_t pos) -> std::uint32_t {
        std::uint32_t value = 0;
        for (size_t i = 0; i < 4 && pos + i < tail_size; ++i) value |= static_cast<std::uint32_t>(tail[pos + i]) << (8 * i);
        return value;
    };
    if (tail_size >= 9) c += read_tail(8);
    if (tail_size >= 5) b += read_tail(4);
    if (tail_size >= 1) a += read_tail(0);
    if (tail_size == 0) return c;
    c = (c ^ b) - rot32(b, 14);
    a = (a ^ c) - rot32(c, 11);
    b = (b ^ a) - rot32(a, 25);
    c = (c ^ b) - rot32(b, 16);
    a = (a ^ c) - rot32(c, 4);
    b = (b ^ a) - rot32(a, 14);
    c = (c ^ b) - rot32(b, 24);
    return c;
}

class VfsPathResolver {
public:
    explicit VfsPathResolver(std::vector<char> data, size_t max_cache_entries = 200000, bool compact = false)
        : data_(std::move(data)), max_cache_entries_(max_cache_entries), compact_(compact) {}

    std::string full_path(std::uint32_t offset) {
        if (compact_ && offset != 0xFFFFFFFFu && offset >= data_.size()) throw std::runtime_error("Compact VFS offset is outside the name block");
        if (offset >= data_.size()) return {};
        auto cached = cache_.find(offset);
        if (cached != cache_.end()) return cached->second;
        std::vector<std::pair<std::uint32_t, std::string>> parts;
        std::set<std::uint32_t> seen;
        std::uint32_t current = offset;
        std::string base;
        while (current < data_.size()) {
            if (seen.count(current)) break;
            seen.insert(current);
            auto parent_cached = cache_.find(current);
            if (parent_cached != cache_.end()) {
                base = parent_cached->second;
                break;
            }
            if (compact_) {
                const auto part = cdmw::archive::compact_name_part(data_, current);
                parts.emplace_back(current, part.text);
                current = part.parent;
                if (parts.size() > 255) throw std::runtime_error("Compact VFS path is too deep");
                continue;
            }
            const size_t pos = static_cast<size_t>(current);
            if (pos + 5 > data_.size()) break;
            const std::uint32_t parent = read_u32(data_, pos);
            const auto part_len = static_cast<unsigned char>(data_[pos + 4]);
            if (pos + 5 + part_len > data_.size()) break;
            std::string part(data_.begin() + static_cast<std::ptrdiff_t>(pos + 5), data_.begin() + static_cast<std::ptrdiff_t>(pos + 5 + part_len));
            parts.emplace_back(current, part);
            current = parent;
            if (parts.size() > 255) break;
        }
        std::string built = base;
        for (auto it = parts.rbegin(); it != parts.rend(); ++it) {
            built += it->second;
            if (cache_.size() < max_cache_entries_) cache_[it->first] = built;
        }
        auto result = cache_.find(offset);
        return result != cache_.end() ? result->second : built;
    }

private:
    std::vector<char> data_;
    size_t max_cache_entries_;
    bool compact_;
    std::unordered_map<std::uint32_t, std::string> cache_;
};

struct Entry {
    int source_index = 0;
    std::string path;
    fs::path pamt_path;
    fs::path paz_file;
    std::uint32_t offset = 0;
    std::uint32_t comp_size = 0;
    std::uint32_t orig_size = 0;
    std::uint16_t flags = 0;
    std::uint16_t paz_index = 0;
};

std::string extension_for(const std::string& path) {
    const size_t slash = path.find_last_of("/\\");
    const size_t dot = path.find_last_of('.');
    if (dot == std::string::npos || (slash != std::string::npos && dot <= slash)) return {};
    return lower_copy(path.substr(dot));
}

std::string basename_for(const std::string& path) {
    const size_t slash = path.find_last_of("/\\");
    return slash == std::string::npos ? path : path.substr(slash + 1);
}

int slash_depth_for(const std::string& path) {
    return static_cast<int>(std::count(path.begin(), path.end(), '/'));
}

std::string package_label_for(const Entry& entry) {
    return utf8_text(entry.pamt_path.parent_path().filename()) + "/" + utf8_text(entry.pamt_path.filename());
}

std::vector<std::string> split_parts(const std::string& text) {
    std::vector<std::string> parts;
    std::stringstream stream(text);
    std::string part;
    while (std::getline(stream, part, '/')) {
        if (!part.empty() && part != "." && part != "..") parts.push_back(part);
    }
    return parts;
}

std::string key_join(const std::vector<std::string>& parts, size_t count) {
    std::string out;
    for (size_t i = 0; i < count && i < parts.size(); ++i) {
        if (!out.empty()) out += "/";
        out += parts[i];
    }
    return out;
}

std::vector<std::string> folder_parts_for_tree(const Entry& entry) {
    std::string normalized = slash_copy(entry.path);
    const size_t slash = normalized.find_last_of('/');
    if (slash == std::string::npos) return {};
    return split_parts(normalized.substr(0, slash));
}

std::vector<std::string> structure_parts_for(const Entry& entry) {
    std::vector<std::string> parts;
    std::string package = lower_copy(utf8_text(entry.pamt_path.parent_path().filename()));
    parts.push_back(package.empty() ? "package" : package);
    std::string normalized = lower_copy(slash_copy(entry.path));
    const size_t slash = normalized.find_last_of('/');
    if (slash != std::string::npos) {
        std::vector<std::string> folders = split_parts(normalized.substr(0, slash));
        parts.insert(parts.end(), folders.begin(), folders.end());
    }
    return parts;
}

bool is_previewable_ext(const std::string& ext) {
    static const std::set<std::string> exts = {
        ".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp", ".webp",
        ".wem", ".bnk", ".wav", ".mp4", ".xml", ".json", ".cfg", ".lua", ".txt",
        ".pam", ".pamlod", ".pac", ".pathc", ".hkx", ".hkt", ".meshinfo", ".prefab", ".pappt", ".pamhc"
    };
    return exts.count(ext) != 0;
}

std::string normalize_extension(std::string ext) {
    ext = lower_copy(ext);
    if (ext.empty() || ext == "*" || ext == "all" || ext == ".*") return ext;
    return ext[0] == '.' ? ext : "." + ext;
}

std::string stem_for_path(const std::string& path) {
    std::string base = basename_for(slash_copy(path));
    const size_t dot = base.find_last_of('.');
    if (dot != std::string::npos) base = base.substr(0, dot);
    return lower_copy(base);
}

std::string package_group_for(const Entry& entry) {
    return lower_copy(utf8_text(entry.pamt_path.parent_path().filename()));
}

bool starts_with(const std::string& text, const std::string& prefix) {
    return text.rfind(prefix, 0) == 0;
}

std::string strip_model_variant_suffix(std::string stem) {
    stem = lower_copy(stem);
    static const std::vector<std::string> suffixes = {
        "_index01_l", "_index01_r", "_index02_l", "_index02_r", "_index03_l", "_index03_r",
        "_index01", "_index02", "_index03", "_sub01", "_sub02", "_sub03", "_l", "_r", "_u", "_s", "_t", "_c", "_d"
    };
    auto strip_non_sheath = [&](std::string& value) {
        bool changed = true;
        while (changed) {
            changed = false;
            for (const std::string& suffix : suffixes) {
                if (
                    value.size() > suffix.size()
                    && std::equal(suffix.rbegin(), suffix.rend(), value.rbegin())
                ) {
                    value.resize(value.size() - suffix.size());
                    changed = true;
                    break;
                }
            }
        }
    };
    strip_non_sheath(stem);
    bool has_sheath = false;
    if (stem.size() > 3 && stem.compare(stem.size() - 3, 3, "_in") == 0) {
        has_sheath = true;
        stem.resize(stem.size() - 3);
        strip_non_sheath(stem);
    }
    if (stem.size() >= 2 && std::isdigit(static_cast<unsigned char>(stem[stem.size() - 2])) && std::isalpha(static_cast<unsigned char>(stem.back()))) {
        stem.pop_back();
    }
    if (has_sheath && !stem.empty()) {
        stem += "_in";
    }
    return stem;
}

std::vector<std::string> model_candidate_bases(const std::string& stem) {
    std::vector<std::string> out;
    std::set<std::string> seen;
    auto add = [&](std::string value) {
        value = lower_copy(value);
        if (!value.empty() && !seen.count(value)) {
            seen.insert(value);
            out.push_back(value);
        }
    };
    add(stem);
    add(strip_model_variant_suffix(stem));
    return out;
}

bool ends_with(const std::string& text, const std::string& suffix) {
    return suffix.size() <= text.size() && std::equal(suffix.rbegin(), suffix.rend(), text.rbegin());
}

bool common_technical_suffix(const std::string& path_lower) {
    static const std::vector<std::string> suffixes = {
        "_n.dds", "_nm.dds", "_nrm.dds", "_normal.dds", "_normalmap.dds", "_sp.dds", "_spec.dds",
        "_specular.dds", "_m.dds", "_mask.dds", "_orm.dds", "_rma.dds", "_mra.dds", "_arm.dds",
        "_ao.dds", "_metal.dds", "_metallic.dds", "_rough.dds", "_roughness.dds", "_gloss.dds",
        "_smooth.dds", "_height.dds", "_hgt.dds", "_disp.dds", "_displacement.dds", "_dmap.dds",
        "_bump.dds", "_parallax.dds", "_pom.dds", "_ssdm.dds", "_vector.dds", "_dr.dds", "_op.dds",
        "_wn.dds", "_flow.dds", "_velocity.dds", "_pos.dds", "_position.dds", "_pivot.dds",
        "_depth.dds", "_pivotpos.dds", "_ma.dds", "_mg.dds", "_o.dds", "_emi.dds", "_emc.dds",
        "_subsurface.dds", "_1bit.dds", "_mask_amg.dds", "_d.dds"
    };
    for (const std::string& suffix : suffixes) {
        if (ends_with(path_lower, suffix)) return true;
    }
    return false;
}

std::vector<Entry> parse_pamt(const fs::path& pamt_path) {
    std::vector<char> data = read_binary(pamt_path);
    if (data.size() < 12) throw std::runtime_error(utf8_text(pamt_path) + " is too small");
    size_t off = 0;
    (void)read_u32(data, off);
    const std::uint32_t paz_count = read_u32(data, off + 4);
    off += 12;
    off += static_cast<size_t>(paz_count) * 12u;
    if (off + 4 > data.size()) throw std::runtime_error("paz table is truncated");
    const std::uint32_t dir_block_size = read_u32(data, off);
    off += 4;
    if (off + dir_block_size > data.size()) throw std::runtime_error("directory block is truncated");
    std::vector<char> directory(data.begin() + static_cast<std::ptrdiff_t>(off), data.begin() + static_cast<std::ptrdiff_t>(off + dir_block_size));
    off += dir_block_size;
    if (off + 4 > data.size()) throw std::runtime_error("file-name block length is truncated");
    const std::uint32_t file_name_block_size = read_u32(data, off);
    off += 4;
    if (off + file_name_block_size > data.size()) throw std::runtime_error("file-name block is truncated");
    std::vector<char> file_names(data.begin() + static_cast<std::ptrdiff_t>(off), data.begin() + static_cast<std::ptrdiff_t>(off + file_name_block_size));
    off += file_name_block_size;
    if (off + 4 > data.size()) throw std::runtime_error("folder table length is truncated");
    const std::uint32_t folder_count = read_u32(data, off);
    off += 4;
    const size_t folder_table_offset = off;
    off += static_cast<size_t>(folder_count) * 16u;
    if (off + 4 > data.size()) throw std::runtime_error("file table length is truncated");
    const std::uint32_t file_count = read_u32(data, off);
    off += 4;
    const size_t file_table_offset = off;
    if (off + static_cast<size_t>(file_count) * 20u > data.size()) throw std::runtime_error("file table is truncated");

    const auto extensions = cdmw::archive::pamt_extensions(data, file_table_offset + static_cast<size_t>(file_count) * 20);
    VfsPathResolver file_resolver(std::move(file_names), 200000, !extensions.empty());
    VfsPathResolver dir_resolver(std::move(directory), 50000, !extensions.empty());
    struct FolderRange { std::uint32_t start; std::uint32_t end; std::string dir; };
    std::vector<FolderRange> ranges;
    for (std::uint32_t i = 0; i < folder_count; ++i) {
        const size_t row = folder_table_offset + static_cast<size_t>(i) * 16u;
        const std::uint32_t name_offset = read_u32(data, row + 4);
        const std::uint32_t file_start = read_u32(data, row + 8);
        const std::uint32_t count = read_u32(data, row + 12);
        if (count == 0) continue;
        ranges.push_back({file_start, file_start + count, slash_copy(dir_resolver.full_path(name_offset))});
    }
    std::sort(ranges.begin(), ranges.end(), [](const FolderRange& a, const FolderRange& b) { return a.start < b.start; });
    std::unordered_map<std::uint32_t, fs::path> paz_files;
    for (std::uint32_t i = 0; i < paz_count; ++i) {
        const auto id = read_u32(data, 12 + static_cast<size_t>(i) * 12);
        if (id > 0xFFFFu || !paz_files.emplace(id, pamt_path.parent_path() / (std::to_string(id) + ".paz")).second)
            throw std::runtime_error("PAMT has duplicate or invalid PAZ identifiers");
    }
    std::vector<Entry> entries;
    entries.reserve(file_count);
    size_t folder_cursor = 0;
    for (std::uint32_t i = 0; i < file_count; ++i) {
        const size_t row = file_table_offset + static_cast<size_t>(i) * 20u;
        const std::uint32_t name_offset = read_u32(data, row);
        Entry entry;
        entry.path = slash_copy(file_resolver.full_path(name_offset)) + cdmw::archive::pamt_extension(extensions, read_u16(data, row + 18));
        while (folder_cursor < ranges.size() && i >= ranges[folder_cursor].end) ++folder_cursor;
        if (folder_cursor < ranges.size() && i >= ranges[folder_cursor].start && i < ranges[folder_cursor].end && !ranges[folder_cursor].dir.empty()) {
            entry.path = ranges[folder_cursor].dir + "/" + entry.path;
        }
        entry.pamt_path = pamt_path;
        entry.offset = read_u32(data, row + 4);
        entry.comp_size = read_u32(data, row + 8);
        entry.orig_size = read_u32(data, row + 12);
        entry.paz_index = read_u16(data, row + 16);
        entry.flags = read_u16(data, row + 18);
        if (paz_files.count(entry.paz_index) == 0) throw std::runtime_error("invalid paz index");
        entry.paz_file = paz_files[entry.paz_index];
        entries.push_back(std::move(entry));
    }
    return entries;
}

std::vector<Entry> scan_package_root(const fs::path& package_root) {
    std::vector<fs::path> pamt_files;
    if (fs::is_regular_file(cdmw::long_path(package_root)) && lower_copy(utf8_text(package_root.extension())) == ".pamt") {
        pamt_files.push_back(package_root);
    } else {
        // Walk the extended-length form; report each file under the root as given.
        const fs::path long_root = cdmw::long_path(package_root);
        for (fs::recursive_directory_iterator it(long_root), end; it != end; ++it) {
            const fs::directory_entry& item = *it;
            if (it.depth() == 0 && item.is_directory() && lower_copy(utf8_text(item.path().filename())) == "cdmods") {
                it.disable_recursion_pending();
                continue;
            }
            if (item.is_regular_file() && lower_copy(utf8_text(item.path().extension())) == ".pamt")
                pamt_files.push_back(package_root / item.path().lexically_relative(long_root));
        }
    }
    if (pamt_files.empty()) throw std::runtime_error("no .pamt files were found under " + utf8_text(package_root));
    std::sort(pamt_files.begin(), pamt_files.end());
    std::vector<Entry> all;
    for (const fs::path& pamt : pamt_files) {
        std::vector<Entry> entries = parse_pamt(pamt);
        all.insert(all.end(), std::make_move_iterator(entries.begin()), std::make_move_iterator(entries.end()));
    }
    return all;
}

std::string entries_json(const std::vector<Entry>& entries) {
    std::ostringstream out;
    out << "{\"status\":\"ok\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
        << ",\"entry_count\":" << entries.size() << ",\"entries\":[";
    for (size_t i = 0; i < entries.size(); ++i) {
        const Entry& e = entries[i];
        if (i) out << ",";
        out << "{\"path\":\"" << json_escape(e.path)
            << "\",\"pamt_path\":\"" << json_escape(path_text(e.pamt_path))
            << "\",\"paz_file\":\"" << json_escape(path_text(e.paz_file))
            << "\",\"offset\":" << e.offset
            << ",\"comp_size\":" << e.comp_size
            << ",\"orig_size\":" << e.orig_size
            << ",\"flags\":" << e.flags
            << ",\"paz_index\":" << e.paz_index << "}";
    }
    out << "]}";
    return out.str();
}

std::vector<std::string> split_tsv(const std::string& line) {
    std::vector<std::string> fields;
    std::stringstream stream(line);
    std::string field;
    while (std::getline(stream, field, '\t')) fields.push_back(field);
    return fields;
}

std::vector<Entry> read_entries_tsv(const fs::path& path) {
    std::ifstream in(cdmw::long_path(path));
    if (!in) throw std::runtime_error("could not open entries TSV");
    std::vector<Entry> entries;
    std::string line;
    while (std::getline(in, line)) {
        if (line.empty()) continue;
        std::vector<std::string> f = split_tsv(line);
        if (f.size() < 9) continue;
        Entry e;
        e.source_index = std::stoi(f[0]);
        e.path = f[1];
        e.pamt_path = utf8_path(f[2]);
        e.paz_file = utf8_path(f[3]);
        e.offset = static_cast<std::uint32_t>(std::stoul(f[4]));
        e.comp_size = static_cast<std::uint32_t>(std::stoul(f[5]));
        e.orig_size = static_cast<std::uint32_t>(std::stoul(f[6]));
        e.flags = static_cast<std::uint16_t>(std::stoul(f[7]));
        e.paz_index = static_cast<std::uint16_t>(std::stoul(f[8]));
        entries.push_back(std::move(e));
    }
    return entries;
}

void write_progress_json(const fs::path& path, const std::string& stage, long long current, long long total) {
    if (path.empty()) return;
    std::ostringstream out;
    out << "{\"stage\":\"" << json_escape(stage) << "\",\"current\":" << current << ",\"total\":" << total << "}";
    try {
        write_text(path, out.str());
    } catch (...) {
    }
}

struct BrowserOptions {
    std::string filter_text;
    std::string exclude_filter_text;
    std::string extension_filter = "*";
    std::string package_filter_text;
    std::string structure_filter;
    bool exclude_common_technical_suffixes = false;
    int min_size_kb = 0;
    bool previewable_only = false;
    bool build_structure_children = true;
    bool build_tree_index = true;
};

bool entry_matches(const Entry& entry, const BrowserOptions& options) {
    const std::string ext = extension_for(entry.path);
    const std::string normalized_ext = normalize_extension(options.extension_filter);
    if (!normalized_ext.empty() && normalized_ext != "*" && normalized_ext != "all" && normalized_ext != ".*" && ext != normalized_ext) return false;
    const std::string path_lower = lower_copy(slash_copy(entry.path));
    const std::string basename_lower = lower_copy(basename_for(entry.path));
    const std::string filter = lower_copy(options.filter_text);
    if (!filter.empty() && path_lower.find(filter) == std::string::npos && basename_lower.find(filter) == std::string::npos) return false;
    const std::string exclude = lower_copy(options.exclude_filter_text);
    if (!exclude.empty() && (path_lower.find(exclude) != std::string::npos || basename_lower.find(exclude) != std::string::npos)) return false;
    if (options.exclude_common_technical_suffixes && common_technical_suffix(path_lower)) return false;
    const std::string package_filter = lower_copy(options.package_filter_text);
    if (!package_filter.empty()) {
        const std::string package_label = lower_copy(package_label_for(entry));
        const std::string pamt_text = lower_copy(path_text(entry.pamt_path));
        if (package_label.find(package_filter) == std::string::npos && pamt_text.find(package_filter) == std::string::npos) return false;
    }
    if (options.min_size_kb > 0 && entry.orig_size < static_cast<std::uint32_t>(options.min_size_kb * 1024)) return false;
    if (options.previewable_only && !is_previewable_ext(ext)) return false;
    const std::string structure_filter = lower_copy(slash_copy(options.structure_filter));
    if (!structure_filter.empty()) {
        std::vector<std::string> parts = structure_parts_for(entry);
        bool matched = false;
        for (size_t i = 1; i <= parts.size(); ++i) {
            if (key_join(parts, i) == structure_filter) {
                matched = true;
                break;
            }
        }
        if (!matched) return false;
    }
    return true;
}

std::string string_array_json(const std::vector<std::string>& key) {
    std::ostringstream out;
    out << "[";
    for (size_t i = 0; i < key.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(key[i]) << "\"";
    }
    out << "]";
    return out.str();
}

std::string structure_children_json(const std::vector<Entry>& entries) {
    std::map<std::string, std::map<std::string, int>> child_counts;
    for (const Entry& entry : entries) {
        std::vector<std::string> parts = structure_parts_for(entry);
        std::string parent;
        std::string child;
        for (const std::string& part : parts) {
            child = child.empty() ? part : child + "/" + part;
            child_counts[parent][child] += 1;
            parent = child;
        }
    }
    std::ostringstream out;
    out << "[";
    bool first_parent = true;
    for (const auto& [parent, children] : child_counts) {
        if (!first_parent) out << ",";
        first_parent = false;
        out << "{\"parent\":\"" << json_escape(parent) << "\",\"children\":[";
        bool first_child = true;
        for (const auto& [child, count] : children) {
            if (!first_child) out << ",";
            first_child = false;
            out << "[\"" << json_escape(child) << "\"," << count << "]";
        }
        out << "]}";
    }
    out << "]";
    return out.str();
}

struct TreeState {
    std::map<std::vector<std::string>, std::map<std::vector<std::string>, std::string>> child_folders;
    std::map<std::vector<std::string>, std::vector<std::pair<std::string, int>>> direct_files;
    std::map<std::vector<std::string>, std::vector<int>> folder_entry_indexes;
    std::map<std::vector<std::string>, std::tuple<int, std::uint64_t, std::uint64_t>> folder_stats;
};

TreeState build_tree(const std::vector<Entry>& filtered) {
    TreeState state;
    for (size_t i = 0; i < filtered.size(); ++i) {
        const Entry& entry = filtered[i];
        const int index = static_cast<int>(i);
        const std::vector<std::string> folder_key = folder_parts_for_tree(entry);
        state.direct_files[folder_key].push_back({lower_copy(basename_for(entry.path)), index});
        state.folder_entry_indexes[{}].push_back(index);
        auto& root_stats = state.folder_stats[{}];
        root_stats = {std::get<0>(root_stats) + 1, std::get<1>(root_stats) + entry.orig_size, std::get<2>(root_stats) + entry.comp_size};
        std::vector<std::string> parent;
        std::vector<std::string> child;
        for (const std::string& part : folder_key) {
            child.push_back(part);
            state.child_folders[parent][child] = part;
            state.folder_entry_indexes[child].push_back(index);
            auto& stats = state.folder_stats[child];
            stats = {std::get<0>(stats) + 1, std::get<1>(stats) + entry.orig_size, std::get<2>(stats) + entry.comp_size};
            parent = child;
        }
    }
    return state;
}

std::string tree_json(const TreeState& state) {
    std::ostringstream out;
    out << "\"tree_child_folders\":[";
    bool first = true;
    for (const auto& [parent, children] : state.child_folders) {
        if (!first) out << ",";
        first = false;
        out << "{\"parent\":" << string_array_json(parent) << ",\"children\":[";
        bool first_child = true;
        for (const auto& [child_key, leaf] : children) {
            if (!first_child) out << ",";
            first_child = false;
            out << "[\"" << json_escape(leaf) << "\"," << string_array_json(child_key) << "]";
        }
        out << "]}";
    }
    out << "],\"tree_direct_files\":[";
    first = true;
    for (auto row : state.direct_files) {
        auto files = row.second;
        std::sort(files.begin(), files.end());
        if (!first) out << ",";
        first = false;
        out << "{\"folder\":" << string_array_json(row.first) << ",\"indexes\":[";
        for (size_t i = 0; i < files.size(); ++i) {
            if (i) out << ",";
            out << files[i].second;
        }
        out << "]}";
    }
    out << "],\"tree_folder_entry_indexes\":[";
    first = true;
    for (const auto& [folder, indexes] : state.folder_entry_indexes) {
        if (!first) out << ",";
        first = false;
        out << "{\"folder\":" << string_array_json(folder) << ",\"indexes\":[";
        for (size_t i = 0; i < indexes.size(); ++i) {
            if (i) out << ",";
            out << indexes[i];
        }
        out << "]}";
    }
    out << "],\"tree_folder_preview_stats\":[";
    first = true;
    for (const auto& [folder, stats] : state.folder_stats) {
        if (!first) out << ",";
        first = false;
        out << "{\"folder\":" << string_array_json(folder) << ",\"stats\":["
            << std::get<0>(stats) << "," << std::get<1>(stats) << "," << std::get<2>(stats) << "]}";
    }
    out << "]";
    return out.str();
}

int run_scan_job(const fs::path& job_path, const fs::path& report_path) {
    try {
        const std::string job = read_text(job_path);
        const fs::path package_root = utf8_path(find_string_value(job, "package_root"));
        std::vector<Entry> entries = scan_package_root(package_root);
        write_text(report_path, entries_json(entries));
        return 0;
    } catch (const std::exception& exc) {
        write_text(report_path, std::string("{\"status\":\"error\",\"backend\":\"") + kBackend + "\",\"message\":\"" + json_escape(exc.what()) + "\"}");
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

int run_browser_state_job(const fs::path& job_path, const fs::path& report_path) {
    try {
        const std::string job = read_text(job_path);
        BrowserOptions options;
        options.filter_text = find_string_value(job, "filter_text");
        options.exclude_filter_text = find_string_value(job, "exclude_filter_text");
        options.extension_filter = find_string_value(job, "extension_filter");
        options.package_filter_text = find_string_value(job, "package_filter_text");
        options.structure_filter = find_string_value(job, "structure_filter");
        options.exclude_common_technical_suffixes = find_bool_value(job, "exclude_common_technical_suffixes", false);
        options.min_size_kb = static_cast<int>(find_int_value(job, "min_size_kb", 0));
        options.previewable_only = find_bool_value(job, "previewable_only", false);
        options.build_structure_children = find_bool_value(job, "build_structure_children", true);
        options.build_tree_index = find_bool_value(job, "build_tree_index", true);
        std::vector<Entry> entries = read_entries_tsv(utf8_path(find_string_value(job, "entries_tsv")));
        std::vector<Entry> filtered;
        std::vector<int> filtered_indexes;
        filtered.reserve(entries.size());
        for (const Entry& entry : entries) {
            if (entry_matches(entry, options)) {
                filtered_indexes.push_back(entry.source_index);
                filtered.push_back(entry);
            }
        }
        int dds_count = 0;
        for (const Entry& entry : filtered) {
            if (extension_for(entry.path) == ".dds") ++dds_count;
        }
        std::ostringstream out;
        out << "{\"status\":\"ok\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
            << ",\"filtered_indexes\":[";
        for (size_t i = 0; i < filtered_indexes.size(); ++i) {
            if (i) out << ",";
            out << filtered_indexes[i];
        }
        out << "],\"structure_children\":";
        out << (options.build_structure_children ? structure_children_json(entries) : "[]");
        out << ",";
        if (options.build_tree_index) {
            out << tree_json(build_tree(filtered));
        } else {
            out << "\"tree_child_folders\":[],\"tree_direct_files\":[],\"tree_folder_entry_indexes\":[],\"tree_folder_preview_stats\":[]";
        }
        out << ",\"tree_index_ready\":" << (options.build_tree_index ? "true" : "false") << ",\"dds_count\":" << dds_count << "}";
        write_text(report_path, out.str());
        return 0;
    } catch (const std::exception& exc) {
        write_text(report_path, std::string("{\"status\":\"error\",\"backend\":\"") + kBackend + "\",\"message\":\"" + json_escape(exc.what()) + "\"}");
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

int run_derived_index_job(const fs::path& entries_path, const fs::path& report_path, const fs::path& progress_path) {
    try {
        std::vector<Entry> entries = read_entries_tsv(entries_path);
        write_progress_json(progress_path, "index", 0, static_cast<long long>(entries.size()));
        std::map<std::string, std::vector<int>> path_rows;
        std::map<std::string, std::vector<int>> basename_rows;
        std::map<std::string, std::vector<int>> extension_rows;
        for (size_t i = 0; i < entries.size(); ++i) {
            const Entry& entry = entries[i];
            const int index = static_cast<int>(i);
            const std::string normalized_path = lower_copy(slash_copy(entry.path));
            const std::string basename = lower_copy(basename_for(entry.path));
            const std::string ext = normalize_extension(extension_for(entry.path));
            if (!normalized_path.empty()) path_rows[normalized_path].push_back(index);
            if (!basename.empty()) basename_rows[basename].push_back(index);
            if (!ext.empty()) extension_rows[ext].push_back(index);
            if ((i + 1) % 100000 == 0) {
                write_progress_json(progress_path, "index", static_cast<long long>(i + 1), static_cast<long long>(entries.size()));
            }
        }
        for (auto& row : basename_rows) {
            std::vector<int>& rows = row.second;
            std::sort(rows.begin(), rows.end(), [&](int left, int right) {
                const std::string left_path = lower_copy(slash_copy(entries[static_cast<size_t>(left)].path));
                const std::string right_path = lower_copy(slash_copy(entries[static_cast<size_t>(right)].path));
                const int left_depth = slash_depth_for(left_path);
                const int right_depth = slash_depth_for(right_path);
                if (left_depth != right_depth) return left_depth > right_depth;
                if (left_path.size() != right_path.size()) return left_path.size() > right_path.size();
                return left_path < right_path;
            });
        }
        auto write_rows_json = [](std::ostream& out, const std::map<std::string, std::vector<int>>& rows_by_key) {
            out << "[";
            bool first_row = true;
            for (const auto& row : rows_by_key) {
                if (!first_row) out << ",";
                first_row = false;
                out << "[\"" << json_escape(row.first) << "\",[";
                for (size_t i = 0; i < row.second.size(); ++i) {
                    if (i) out << ",";
                    out << row.second[i];
                }
                out << "]]";
            }
            out << "]";
        };
        if (!report_path.parent_path().empty()) fs::create_directories(cdmw::long_path(report_path.parent_path()));
        std::ofstream out(cdmw::long_path(report_path), std::ios::binary | std::ios::trunc);
        if (!out) throw std::runtime_error("could not write " + utf8_text(report_path));
        out << "{\"status\":\"ok\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
            << ",\"entry_count\":" << entries.size()
            << ",\"path_rows\":";
        write_rows_json(out, path_rows);
        out << ",\"basename_rows\":";
        write_rows_json(out, basename_rows);
        out << ",\"extension_rows\":";
        write_rows_json(out, extension_rows);
        out << "}";
        if (!out) throw std::runtime_error("could not finish writing " + utf8_text(report_path));
        write_progress_json(progress_path, "complete", static_cast<long long>(entries.size()), static_cast<long long>(entries.size()));
        return 0;
    } catch (const std::exception& exc) {
        write_text(report_path, std::string("{\"status\":\"error\",\"backend\":\"") + kBackend + "\",\"message\":\"" + json_escape(exc.what()) + "\"}");
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

struct NativeItemRecord {
    int item_id = 0;
    std::string internal_name;
    std::string display_name;
    std::string description;
    std::string equip_type;
    int game_category = -1;
    int item_type = -1;
    bool housing_only = false;
    bool test_memo = false;
    int wearer_mask = -1;
    bool is_dlc = false;
    std::vector<std::string> localized_names;
    std::vector<std::uint32_t> prefab_hashes;
    std::vector<std::string> model_stems;
    std::vector<std::string> pac_files;
    std::vector<std::string> icon_paths;
    std::vector<std::string> material_tags;
};

void add_unique(std::vector<std::string>& values, const std::string& value) {
    if (value.empty()) return;
    if (std::find(values.begin(), values.end(), value) == values.end()) values.push_back(value);
}

std::vector<char> decode_paloc_container(std::vector<char> data) {
    if (data.size() < 5 || !std::equal(data.begin(), data.begin() + 5, "paloc")) return data;
    constexpr size_t header_size = 512;
    constexpr size_t maximum_payload = 256 * 1024 * 1024;
    if (data.size() < header_size) throw std::runtime_error("PALOC container header is truncated");
    if (read_u32(data, 5) != 0) throw std::runtime_error("unsupported PALOC container version");
    if (read_u32(data, 9) != data.size() - header_size)
        throw std::runtime_error("PALOC container compressed size does not match its bytes");
    const size_t decoded_size = read_u32(data, 13);
    if (decoded_size < 4 || decoded_size > maximum_payload)
        throw std::runtime_error("PALOC container uncompressed size is out of bounds");

    // PALOC's LZ4 block is independent of the outer PAZ compression flags.
    std::vector<char> output(decoded_size);
    size_t input_position = header_size;
    size_t output_position = 0;
    auto read_length = [&](size_t length) {
        if (length == 15) {
            unsigned char extension;
            do {
                if (input_position == data.size()) throw std::runtime_error("PALOC LZ4 length is truncated");
                extension = static_cast<unsigned char>(data[input_position++]);
                if (length > maximum_payload - extension) throw std::runtime_error("PALOC LZ4 length is out of bounds");
                length += extension;
            } while (extension == 255);
        }
        return length;
    };
    while (input_position < data.size()) {
        const auto token = static_cast<unsigned char>(data[input_position++]);
        const size_t literal_length = read_length(token >> 4);
        if (literal_length > data.size() - input_position || literal_length > output.size() - output_position)
            throw std::runtime_error("PALOC LZ4 literal run is outside its buffer");
        std::copy_n(data.data() + input_position, literal_length, output.data() + output_position);
        input_position += literal_length;
        output_position += literal_length;
        if (input_position == data.size()) break;
        if (data.size() - input_position < 2) throw std::runtime_error("PALOC LZ4 match offset is truncated");
        const size_t match_offset = static_cast<unsigned char>(data[input_position])
            | (static_cast<size_t>(static_cast<unsigned char>(data[input_position + 1])) << 8);
        input_position += 2;
        if (match_offset == 0 || match_offset > output_position)
            throw std::runtime_error("PALOC LZ4 match offset is invalid");
        const size_t match_length = read_length(token & 0x0F) + 4;
        if (match_length > output.size() - output_position)
            throw std::runtime_error("PALOC LZ4 match run is outside its output buffer");
        for (size_t index = 0; index < match_length; ++index)
            output[output_position + index] = output[output_position - match_offset + index];
        output_position += match_length;
    }
    if (output_position != output.size()) throw std::runtime_error("PALOC container decoded size does not match its payload");
    return output;
}

std::map<std::string, std::string> parse_localization_bin(const std::vector<char>& data) {
    std::map<std::string, std::string> rows;
    size_t pos = 0;
    while (pos + 8 < data.size()) {
        const std::uint32_t slen = read_u32(data, pos);
        if (slen > 0 && slen <= 50000 && pos + 4 + slen <= data.size()) {
            std::string id(data.begin() + static_cast<std::ptrdiff_t>(pos + 4), data.begin() + static_cast<std::ptrdiff_t>(pos + 4 + slen));
            bool digits = slen >= 6 && slen <= 20 && std::all_of(id.begin(), id.end(), [](unsigned char ch) { return std::isdigit(ch); });
            const size_t text_pos = pos + 4 + slen;
            if (digits && text_pos + 4 < data.size()) {
                const std::uint32_t text_len = read_u32(data, text_pos);
                if (text_len > 0 && text_len < 50000 && text_pos + 4 + text_len <= data.size()) {
                    std::string text(data.begin() + static_cast<std::ptrdiff_t>(text_pos + 4), data.begin() + static_cast<std::ptrdiff_t>(text_pos + 4 + text_len));
                    rows[id] = text;
                    pos = text_pos + 4 + text_len;
                    continue;
                }
            }
        }
        ++pos;
    }
    return rows;
}

std::string normalize_icon_model_stem(std::string value) {
    value = slash_copy(value);
    value = basename_for(value);
    value = lower_copy(value);
    const std::string ext = extension_for(value);
    if (ext == ".pac" || ext == ".prefab" || ext == ".pact") {
        value.resize(value.size() - ext.size());
    }
    return value;
}

// One row of the `.pabgh` companion: a primary key and where the matching
// `.pabgb` row starts. A row runs to the next offset (or carries its explicit
// 1.0.0.3840 size), so the directory gives every record an exact boundary.
struct PabghDirectoryRow {
    std::vector<unsigned char> key;
    std::uint32_t offset = 0;
    size_t key_offset = 0;
    std::string string_key;
    std::uint32_t size = 0;
    bool indexed_3840 = false;
};

enum class TableKeyLayout { Inline, Named, StringInfo };

bool resolve_pabgh_directory(
    const std::vector<char>& header,
    const std::vector<char>& payload,
    std::vector<PabghDirectoryRow>& rows,
    TableKeyLayout layout = TableKeyLayout::Inline
);

std::map<std::uint32_t, std::string> parse_stringinfo_hashes(
    const std::vector<char>& data,
    const std::vector<char>* header = nullptr
) {
    std::map<std::uint32_t, std::string> hashes;
    auto record_icon = [&](std::string text) {
        while (!text.empty() && text.back() == '\0') text.pop_back();
        const std::string lower = lower_copy(text);
        std::string prefix;
        for (const char* candidate : {"itemicon_prefab_", "itemicon_", "icon_prefab_", "icon_"}) {
            if (starts_with(lower, candidate)) {
                prefix = candidate;
                break;
            }
        }
        if (prefix.empty()) return;
        std::string model_stem = normalize_icon_model_stem(text.substr(prefix.size()));
        if (starts_with(model_stem, "cd_") && model_stem != "cd_t9999_empty") {
            const std::uint32_t computed_hash = hashlittle_bytes(text, 0xC5EDE);
            hashes[computed_hash] = model_stem;
            hashes[hashlittle_bytes(model_stem, 0xC5EDE)] = model_stem;
        }
    };

    if (header != nullptr && !header->empty()) {
        std::vector<PabghDirectoryRow> rows;
        if (resolve_pabgh_directory(*header, data, rows, TableKeyLayout::StringInfo)) {
            for (size_t index = 0; index < rows.size(); ++index) {
                const size_t start = rows[index].offset;
                const size_t end = rows[index].size > 0
                    ? start + rows[index].size
                    : (index + 1 < rows.size() ? rows[index + 1].offset : data.size());
                if (start + 13 > end || end > data.size() || data[start + 8] != 0) continue;
                const auto slen = read_u32(data, start + 9);
                if (slen != end - start - 13) continue;
                record_icon(std::string(data.begin() + static_cast<std::ptrdiff_t>(start + 13),
                                        data.begin() + static_cast<std::ptrdiff_t>(end)));
            }
            return hashes;
        }
    }

    size_t pos = 0;
    while (pos + 8 < data.size()) {
        const std::uint32_t slen = read_u32(data, pos);
        if (slen >= 3 && slen <= 180 && pos + 4 + slen + 4 <= data.size()) {
            std::string text(data.begin() + static_cast<std::ptrdiff_t>(pos + 4), data.begin() + static_cast<std::ptrdiff_t>(pos + 4 + slen));
            while (!text.empty() && text.back() == '\0') text.pop_back();
            const std::string lower = lower_copy(text);
            std::string prefix;
            for (const char* candidate : {"itemicon_prefab_", "itemicon_", "icon_prefab_", "icon_"}) {
                if (starts_with(lower, candidate)) {
                    prefix = candidate;
                    break;
                }
            }
            if (!prefix.empty()) {
                std::string model_stem = normalize_icon_model_stem(text.substr(prefix.size()));
                if (starts_with(model_stem, "cd_") && model_stem != "cd_t9999_empty") {
                    const std::uint32_t stored_hash = read_u32(data, pos + 4 + slen);
                    hashes[stored_hash] = model_stem;
                    hashes[hashlittle_bytes(text, 0xC5EDE)] = model_stem;
                    hashes[hashlittle_bytes(model_stem, 0xC5EDE)] = model_stem;
                }
            }
            pos += 4 + slen + 8;
            continue;
        }
        ++pos;
    }
    return hashes;
}

std::set<std::string> item_model_semantic_tokens(const std::string& value) {
    static const std::set<std::string> generic = {
        "abyss", "armor", "armour", "character", "common", "customize", "default", "equip", "equipment",
        "hand", "icon", "index", "item", "material", "model", "mysterm", "normal", "prefab", "related",
        "reward", "standard", "sub", "texture", "weapon"
    };
    std::set<std::string> tokens;
    std::string current;
    auto flush = [&]() {
        if (current.size() >= 4 && !std::all_of(current.begin(), current.end(), [](unsigned char ch) { return std::isdigit(ch); })) {
            const std::string token = lower_copy(current);
            if (!generic.count(token)) tokens.insert(token);
        }
        current.clear();
    };
    unsigned char previous = 0;
    for (unsigned char ch : value) {
        if (!std::isalnum(ch)) {
            flush();
            previous = 0;
            continue;
        }
        if (!current.empty() && std::isupper(ch) && (std::islower(previous) || std::isdigit(previous))) flush();
        current.push_back(static_cast<char>(std::tolower(ch)));
        previous = ch;
    }
    flush();
    return tokens;
}

bool item_icon_model_reference_is_compatible(
    const std::string& internal_name,
    const std::string& display_name,
    const std::string& model_stem
) {
    const std::string a = lower_copy(internal_name + " " + display_name);
    const std::string b = lower_copy(model_stem);
    static const std::vector<std::pair<std::string, std::string>> pairs = {
        {"onehandsword", "01_sword"}, {"twohandsword", "02_sword"}, {"twohandspear", "02_spear"},
        {"halberd", "02_alebard"}, {"alebard", "02_alebard"}, {"hammer", "02_hammer"},
        {"spear", "spear"}, {"shield", "03_shield"}, {"backpack", "bag"}, {"ring", "ring"},
        {"earring", "earring"}, {"necklace", "necklace"}, {"helm", "hel"}, {"helmet", "hel"},
        {"armor", "ub"}, {"cloak", "cloak"}, {"glove", "hand"}, {"boots", "foot"}, {"saddle", "horse_ub"},
        {"horsearmor", "horse_ub"}, {"barding", "horse_ub"}, {"dagger", "dagger"}, {"rapier", "rapier"},
        {"axe", "axe"}, {"mace", "mace"}, {"bow", "bow"}, {"crossbow", "crossbow"},
        {"pistol", "pistol"}, {"musket", "musket"}, {"cannon", "cannon"}, {"wand", "wand"},
        {"gauntlet", "hand"}, {"bracer", "hand"}, {"shoe", "foot"}, {"sandal", "foot"},
        {"greave", "foot"}, {"pants", "lb"}, {"trouser", "lb"}, {"skirt", "lb"},
        {"cape", "cloak"}, {"veil", "mask"}, {"pendant", "necklace"}, {"amulet", "necklace"}
    };
    for (const auto& pair : pairs) {
        if (a.find(pair.first) != std::string::npos && b.find(pair.second) != std::string::npos) return true;
    }
    const auto item_tokens = item_model_semantic_tokens(internal_name + " " + display_name);
    const auto model_tokens = item_model_semantic_tokens(model_stem);
    for (const std::string& item_token : item_tokens) {
        if (model_tokens.count(item_token)) return true;
        for (const std::string& model_token : model_tokens) {
            if (
                std::min(item_token.size(), model_token.size()) >= 6
                && (item_token.find(model_token) != std::string::npos || model_token.find(item_token) != std::string::npos)
            ) return true;
        }
    }
    return false;
}

std::vector<std::string> iteminfo_localization_id_candidates(
    const std::vector<char>& data,
    size_t marker_offset,
    size_t marker_size,
    size_t record_end
) {
    const size_t expected = marker_offset + 18;
    const size_t scan_start = marker_offset + marker_size;
    const size_t scan_end = std::min(record_end, marker_offset + 160);
    std::vector<std::string> candidates;
    std::set<std::string> seen;
    auto add_at = [&](size_t offset) {
        if (offset < scan_start || offset + 4 > scan_end) return;
        const std::uint32_t length = read_u32(data, offset);
        if (length <= 5 || length >= 25 || offset + 4 + length > scan_end) return;
        std::string value(
            data.begin() + static_cast<std::ptrdiff_t>(offset + 4),
            data.begin() + static_cast<std::ptrdiff_t>(offset + 4 + length)
        );
        if (
            std::all_of(value.begin(), value.end(), [](unsigned char ch) { return std::isdigit(ch); })
            && seen.insert(value).second
        ) candidates.push_back(value);
    };
    add_at(expected);
    const size_t before = expected > scan_start ? expected - scan_start : 0;
    const size_t after = scan_end > expected ? scan_end - expected : 0;
    for (size_t distance = 1; distance <= std::max(before, after); ++distance) {
        if (distance <= before) add_at(expected - distance);
        if (distance < after) add_at(expected + distance);
    }
    return candidates;
}

bool resolve_indexed_3840_directory(
    const std::vector<char>& header,
    const std::vector<char>& payload,
    std::vector<PabghDirectoryRow>& rows
) {
    static const size_t count_widths[] = {1, 2, 4};
    static const size_t key_widths[] = {1, 2, 4, 8, 12};
    for (size_t count_width : count_widths) {
        if (header.size() < count_width) continue;
        std::uint64_t count = 0;
        for (size_t i = 0; i < count_width; ++i) {
            count |= static_cast<std::uint64_t>(static_cast<unsigned char>(header[i])) << (8 * i);
        }
        if (count == 0) {
            if (header.size() == count_width && payload.empty()) {
                rows.clear();
                return true;
            }
            continue;
        }
        for (size_t key_width : key_widths) {
            size_t pos = count_width;
            bool usable = true;
            std::vector<PabghDirectoryRow> candidate;
            candidate.reserve(static_cast<size_t>(std::min<std::uint64_t>(count, 1000000ULL)));
            for (std::uint64_t index = 0; index < count; ++index) {
                if (pos + key_width + 4 > header.size()) { usable = false; break; }
                PabghDirectoryRow row;
                row.indexed_3840 = true;
                row.key.assign(
                    header.begin() + static_cast<std::ptrdiff_t>(pos),
                    header.begin() + static_cast<std::ptrdiff_t>(pos + key_width)
                );
                pos += key_width;
                const std::uint32_t sk_len = read_u32(header, pos);
                pos += 4;
                if (sk_len > 4096 || pos + static_cast<size_t>(sk_len) + 8 > header.size()) {
                    usable = false;
                    break;
                }
                row.string_key.assign(
                    header.begin() + static_cast<std::ptrdiff_t>(pos),
                    header.begin() + static_cast<std::ptrdiff_t>(pos + sk_len)
                );
                pos += static_cast<size_t>(sk_len);
                row.offset = read_u32(header, pos);
                row.size = read_u32(header, pos + 4);
                pos += 8;
                if (row.size < key_width || static_cast<std::uint64_t>(row.offset) + row.size > payload.size()) {
                    usable = false;
                    break;
                }
                if (!std::equal(row.key.begin(), row.key.end(),
                                reinterpret_cast<const unsigned char*>(payload.data() + row.offset))) {
                    usable = false;
                    break;
                }
                candidate.push_back(std::move(row));
            }
            if (!usable || pos != header.size()) continue;
            std::vector<size_t> order(candidate.size());
            for (size_t i = 0; i < order.size(); ++i) order[i] = i;
            std::sort(order.begin(), order.end(), [&](size_t a, size_t b) {
                if (candidate[a].offset != candidate[b].offset) return candidate[a].offset < candidate[b].offset;
                return candidate[a].size < candidate[b].size;
            });
            std::uint64_t expected = 0;
            bool contiguous = true;
            for (size_t idx : order) {
                if (candidate[idx].offset != expected) { contiguous = false; break; }
                expected += candidate[idx].size;
            }
            if (contiguous && expected == payload.size()) {
                rows = std::move(candidate);
                return true;
            }
        }
    }
    return false;
}

// Both the count field and the primary key are variable width, so resolve them
// by search and confirm the choice against the payload: every row repeats its
// own key inline. A one-row table fits several widths arithmetically, and that
// inline check is the only thing that separates them.
bool resolve_pabgh_directory(
    const std::vector<char>& header,
    const std::vector<char>& payload,
    std::vector<PabghDirectoryRow>& rows,
    TableKeyLayout layout
) {
    static const size_t count_widths[] = {1, 2, 4};
    static const size_t key_widths[] = {1, 2, 4, 8, 12};
    for (size_t count_width : count_widths) {
        if (header.size() < count_width) continue;
        std::uint64_t count = 0;
        for (size_t i = 0; i < count_width; ++i) {
            count |= static_cast<std::uint64_t>(static_cast<unsigned char>(header[i])) << (8 * i);
        }
        if (count == 0) continue;
        const size_t remainder = header.size() - count_width;
        if (remainder % count != 0) continue;
        const size_t row_size = remainder / static_cast<size_t>(count);
        if (row_size < 5) continue;
        const size_t key_width = row_size - 4;
        if (std::find(std::begin(key_widths), std::end(key_widths), key_width) == std::end(key_widths)) continue;

        std::vector<PabghDirectoryRow> candidate;
        candidate.reserve(static_cast<size_t>(count));
        size_t cursor = count_width;
        bool usable = true;
        std::int64_t previous = -1;
        for (std::uint64_t index = 0; index < count; ++index) {
            PabghDirectoryRow row;
            row.key.assign(
                header.begin() + static_cast<std::ptrdiff_t>(cursor),
                header.begin() + static_cast<std::ptrdiff_t>(cursor + key_width)
            );
            row.offset = read_u32(header, cursor + key_width);
            if (static_cast<std::int64_t>(row.offset) <= previous) {
                usable = false;
                break;
            }
            previous = static_cast<std::int64_t>(row.offset);
            candidate.push_back(std::move(row));
            cursor += row_size;
        }
        if (!usable || candidate.empty()) continue;
        if (candidate.front().offset != 0) continue;
        if (candidate.back().offset >= payload.size()) continue;
        bool inline_keys_match = true;
        for (size_t index = 0; index < candidate.size(); ++index) {
            auto& row = candidate[index];
            const size_t end = index + 1 < candidate.size() ? candidate[index + 1].offset : payload.size();
            if (row.offset + key_width > end) { inline_keys_match = false; break; }
            bool inline_match = std::equal(row.key.begin(), row.key.end(),
                reinterpret_cast<const unsigned char*>(payload.data() + row.offset));
            if (layout == TableKeyLayout::Named && inline_match) {
                inline_match = key_width == 4 && row.offset + 8 <= end;
                if (inline_match) {
                    const auto length = read_u32(payload, row.offset + 4);
                    inline_match = length > 0 && length <= 256 && row.offset + 8 + length <= end;
                }
            }
            if (!inline_match) {
                if (key_width != 4) { inline_keys_match = false; break; }
                if (layout == TableKeyLayout::Named && row.offset + 8 <= end) {
                    const auto length = read_u32(payload, row.offset);
                    if (length == 0 || length > 256 || row.offset + 8 + length > end) {
                        inline_keys_match = false; break;
                    }
                    row.key_offset = 4 + length;
                } else if (layout == TableKeyLayout::StringInfo && row.offset + 13 <= end
                        && read_u32(payload, row.offset) == 0 && payload[row.offset + 8] == 0) {
                    row.key_offset = 4;
                } else { inline_keys_match = false; break; }
            }
            for (size_t i = 0; i < key_width; ++i) {
                if (static_cast<unsigned char>(payload[row.offset + row.key_offset + i]) != row.key[i]) {
                    inline_keys_match = false;
                    break;
                }
            }
            if (!inline_keys_match) break;
        }
        if (!inline_keys_match) continue;
        rows = std::move(candidate);
        return true;
    }
    return resolve_indexed_3840_directory(header, payload, rows);
}

// Read a localization key out of an inline `07 7x 00 00 00` sub-record. The
// shape is `tag, u32 repeat-key, u32 length, ascii`.
std::string iteminfo_sub_record_key(
    const std::vector<char>& data,
    size_t row_start,
    size_t row_end,
    unsigned char tag_second
) {
    const unsigned char tag[] = {0x07, tag_second, 0x00, 0x00, 0x00};
    if (row_end > data.size() || row_start >= row_end) return std::string();
    auto it = std::search(
        data.begin() + static_cast<std::ptrdiff_t>(row_start),
        data.begin() + static_cast<std::ptrdiff_t>(row_end),
        std::begin(tag),
        std::end(tag)
    );
    if (it == data.begin() + static_cast<std::ptrdiff_t>(row_end)) return std::string();
    const size_t at = static_cast<size_t>(std::distance(data.begin(), it)) + sizeof(tag);
    if (at + 8 > row_end) return std::string();
    const std::uint32_t length = read_u32(data, at + 4);
    if (length == 0 || length > 64 || at + 8 + length > row_end) return std::string();
    std::string value(data.begin() + static_cast<std::ptrdiff_t>(at + 8), data.begin() + static_cast<std::ptrdiff_t>(at + 8 + length));
    const size_t nul = value.find('\0');
    if (nul != std::string::npos) value.resize(nul);
    return value;
}

// The row's own name field, which follows the repeated primary key.
std::string iteminfo_row_internal_name(const std::vector<char>& data, size_t row_start, size_t row_end, bool name_first = false) {
    if (row_start + 8 > row_end) return std::string();
    const size_t at = row_start + (name_first ? 0 : 4);
    const std::uint32_t length = read_u32(data, at);
    if (length == 0 || length > 256 || row_start + 8 + length > row_end) return std::string();
    std::string value(
        data.begin() + static_cast<std::ptrdiff_t>(at + 4),
        data.begin() + static_cast<std::ptrdiff_t>(at + 4 + length)
    );
    const size_t nul = value.find('\0');
    if (nul != std::string::npos) value.resize(nul);
    return value;
}

// equiptypeinfo is a name table: 113 rows, each a hash key and the equip slot's
// name. Items reference it by that hash, which is what makes the reference
// checkable -- every key is above 2^24, so a value matching one is that key
// rather than an ordinary small integer that happens to collide.
std::map<std::uint32_t, std::string> parse_equiptypeinfo(
    const std::vector<char>& data,
    const std::vector<char>& header
) {
    std::map<std::uint32_t, std::string> types;
    std::vector<PabghDirectoryRow> rows;
    if (!resolve_pabgh_directory(header, data, rows, TableKeyLayout::Named)) return types;
    for (size_t index = 0; index < rows.size(); ++index) {
        const size_t row_start = rows[index].offset;
        const size_t row_end = rows[index].size > 0
            ? row_start + rows[index].size
            : (index + 1 < rows.size() ? rows[index + 1].offset : data.size());
        if (row_start >= row_end || row_end > data.size()) continue;
        const std::string name = rows[index].indexed_3840
            ? rows[index].string_key
            : iteminfo_row_internal_name(data, row_start, row_end, rows[index].key_offset != 0);
        if (!name.empty()) types[read_u32(data, row_start + rows[index].key_offset)] = name;
    }
    return types;
}

// Resolve validated StringInfo keys against assets actually present in the archive.
// Current tables put the key before the text; the legacy icon scanner cannot read them.
std::map<std::uint32_t, std::string> parse_asset_stringinfo(
    const std::vector<char>& data, const std::vector<char>& header, const std::vector<Entry>& entries,
    bool inventory_icons = false
) {
    std::map<std::string, std::string> assets;
    for (const auto& entry : entries) {
        const auto path = lower_copy(slash_copy(entry.path));
        const auto stem = stem_for_path(path);
        if (stem == "cd_t9999_empty" || stem == "itemicon_prefab_cd_t9999_empty") continue;
        if (inventory_icons ? (extension_for(path) == ".dds" && path.find("/icon/") != std::string::npos)
                            : extension_for(path) == ".prefab")
            assets[stem] = inventory_icons ? slash_copy(entry.path) : stem;
    }
    std::vector<PabghDirectoryRow> rows;
    if (!resolve_pabgh_directory(header, data, rows, TableKeyLayout::StringInfo)) throw std::runtime_error("StringInfo row directory is invalid");
    std::map<std::uint32_t, std::string> result;
    for (size_t index = 0; index < rows.size(); ++index) {
        const size_t start = rows[index].offset;
        const size_t end = rows[index].size > 0
            ? start + rows[index].size
            : (index + 1 < rows.size() ? rows[index + 1].offset : data.size());
        if (start + 13 > end || end > data.size()) continue;
        const auto length = read_u32(data, start + 9);
        if (length != end - start - 13) continue;
        const std::string text(data.begin() + start + 13, data.begin() + end);
        if (!rows[index].indexed_3840) {
            const size_t padding = start + (rows[index].key_offset ? 0 : 4);
            if (read_u32(data, padding) != 0) continue;
        }
        if (data[start + 8] != 0) continue;
        const auto key = read_u32(data, start + rows[index].key_offset);
        const auto asset = assets.find(lower_copy(text));
        if (key == hashlittle_bytes(text, 0xC5EDE) && asset != assets.end())
            result[key] = asset->second;
    }
    return result;
}

// Read item rows using the `.pabgh` row directory for exact boundaries. Recall
// is the row count, where the marker scan below recovers 4,142 of 6,508.
// The indexed ItemInfo root stores the equipment reference before the
// localized strings. Check both local string headers against the directory
// key before using the fixed prefix. A zero slot is meaningful (e.g. gems).
bool has_indexed_item_prefix(const std::vector<char>& data, size_t start, size_t end, std::uint32_t key, bool& test_memo) {
    if (end - start < 188 || read_u32(data, start) != key) return false;
    for (size_t i = 21; i <= 50; ++i)
        if (static_cast<unsigned char>(data[start + i]) > 1) return false;
    size_t cursor = start + 162;
    for (int tag : {0x70, 0x71}) {
        if (end - cursor < 13 || data[cursor] != 7 || read_u32(data, cursor + 1) != tag
            || read_u32(data, cursor + 5) != key) return false;
        const auto length = read_u32(data, cursor + 9);
        cursor += 13;
        if (length > 64 || length > end - cursor) return false;
        cursor += length;
    }
    // When the optional second description is absent the next field is the
    // length-prefixed developer memo. Only retain its explicit test marker.
    if (end - cursor >= 5 && data[cursor] == 0) {
        const auto length = read_u32(data, cursor + 1);
        if (length <= 4096 && length <= end - cursor - 5) {
            const std::string memo(data.data() + cursor + 5, length);
            test_memo = memo.find(u8"\uD14C\uC2A4\uD2B8") != std::string::npos;
        }
    }
    return true;
}

// PrefabData is the final list before twelve u16 inventory destinations.
// Accept only a unique, complete list ending at that boundary. Never count
// selectors from dropped models, animations, unrelated fields or icons.
int indexed_wearers(const std::vector<char>& data, size_t start, size_t end) {
    constexpr size_t destinations = 24;
    if (end - start < destinations + 39) return -1;
    const size_t limit = end - destinations;
    int result = -1;
    bool matched = false;
    for (size_t at = std::max(start, limit > 16384 ? limit - 16384 : size_t{0}); at + 39 <= limit; ++at) {
        const auto count = read_u32(data, at);
        if (!count || count > 64 || count > (limit - at - 4) / 35) continue;
        size_t pos = at + 4;
        auto list = [&](size_t width, size_t& values, std::uint32_t& length) {
            if (limit - pos < 4) return false;
            length = read_u32(data, pos);
            pos += 4;
            if (length > 128 || length > (limit - pos) / width) return false;
            values = pos;
            pos += width * length;
            return true;
        };
        bool valid = true, worn = false;
        int mask = 0;
        for (std::uint32_t i = 0; i < count; ++i) {
            if (limit - pos < 35) { valid = false; break; }
            float scale[3];
            std::memcpy(scale, data.data() + pos, sizeof(scale));
            for (float axis : scale)
                if (!std::isfinite(axis) || std::abs(axis) < 0.0001f || std::abs(axis) > 1000.f) valid = false;
            if (!valid) break;
            pos += sizeof(scale);
            size_t names, ignored, selectors;
            std::uint32_t name_count, unused, selector_count;
            if (!list(4, names, name_count) || !list(4, ignored, unused)
                || !list(2, ignored, unused) || !list(4, selectors, selector_count)
                || limit - pos < 7 || static_cast<unsigned char>(data[pos + 4]) > 1
                || static_cast<unsigned char>(data[pos + 5]) > 1 || static_cast<unsigned char>(data[pos + 6]) > 3) {
                valid = false;
                break;
            }
            pos += 7; // docking switch, gimmick, material, prefab role
            if (data[pos - 3] || data[pos - 2] || data[pos - 1] || !name_count || !read_u32(data, names)) continue;
            worn = true;
            if (!selector_count) mask |= 64; // unrestricted
            for (std::uint32_t j = 0; j < selector_count; ++j) {
                // StringInfo keys for player_1 through player_6, in order.
                constexpr std::uint32_t players[] = {0xfc66d914u, 0x26be971fu, 0x87d08287u, 0x7fee75a8u, 0x232f55d4u, 0x1746a59fu};
                const auto key = read_u32(data, selectors + 4 * j);
                for (int p = 0; p < 6; ++p)
                    if (key == players[p]) mask |= 1 << p;
            }
        }
        if (!valid || pos != limit) continue;
        if (matched) return -1;
        matched = true;
        result = worn ? mask : -1;
    }
    return result;
}

std::vector<NativeItemRecord> parse_iteminfo_rows(
    const std::vector<char>& data,
    const std::vector<char>& header,
    const std::map<std::string, std::map<std::string, std::string>>& loc_tables,
    const std::map<std::uint32_t, std::string>& icon_hashes,
    const std::map<std::uint32_t, std::string>& equip_types,
    bool& resolved,
    const std::map<std::uint32_t, std::string>* prefab_names = nullptr,
    const std::map<std::uint32_t, std::string>* exact_icon_paths = nullptr
) {
    std::vector<NativeItemRecord> items;
    std::vector<PabghDirectoryRow> rows;
    resolved = resolve_pabgh_directory(header, data, rows, TableKeyLayout::Named);
    if (!resolved) return items;

    std::set<int> seen_ids;
    for (size_t index = 0; index < rows.size(); ++index) {
        const size_t row_start = rows[index].offset;
        const size_t row_end = rows[index].size > 0
            ? row_start + rows[index].size
            : (index + 1 < rows.size() ? rows[index + 1].offset : data.size());
        if (row_start >= row_end || row_end > data.size()) continue;
        const std::uint32_t item_id = read_u32(data, row_start + rows[index].key_offset);
        if (!seen_ids.insert(static_cast<int>(item_id)).second) continue;

        NativeItemRecord record;
        record.item_id = static_cast<int>(item_id);
        record.internal_name = rows[index].indexed_3840
            ? rows[index].string_key
            : iteminfo_row_internal_name(data, row_start, row_end, rows[index].key_offset != 0);
        const size_t scan_base = rows[index].indexed_3840
            ? (row_start + 9)
            : (row_start + 8 + record.internal_name.size());

        const std::string name_key = iteminfo_sub_record_key(data, row_start, row_end, 0x70);
        const std::string description_key = iteminfo_sub_record_key(data, row_start, row_end, 0x71);

        std::set<std::string> seen_names;
        if (!name_key.empty()) {
            for (const auto& table : loc_tables) {
                auto found = table.second.find(name_key);
                if (found != table.second.end() && !found->second.empty()) {
                    const std::string key = lower_copy(found->second);
                    if (!seen_names.count(key)) {
                        record.localized_names.push_back(found->second);
                        seen_names.insert(key);
                    }
                }
            }
            auto eng_table = loc_tables.find("eng");
            if (eng_table != loc_tables.end()) {
                auto found = eng_table->second.find(name_key);
                if (found != eng_table->second.end()) record.display_name = found->second;
            }
        }
        if (!description_key.empty()) {
            auto eng_table = loc_tables.find("eng");
            if (eng_table != loc_tables.end()) {
                auto found = eng_table->second.find(description_key);
                if (found != eng_table->second.end()) record.description = found->second;
            }
        }

        std::set<std::uint32_t> seen_prefab_hashes;
        size_t scan = row_start;
        while (scan + 15 < row_end && record.prefab_hashes.size() < 128) {
            const unsigned char list_marker = static_cast<unsigned char>(data[scan]);
            if (list_marker != 0x0E && list_marker != 0x0F && list_marker != 0x10) {
                ++scan;
                continue;
            }
            const std::uint32_t count1 = read_u32(data, scan + 3);
            const std::uint32_t count2 = read_u32(data, scan + 7);
            if (!(count1 > 0 && count1 <= 32 && count2 > 0 && count2 <= 32)) {
                ++scan;
                continue;
            }
            const size_t list_end = scan + 11 + static_cast<size_t>(count2) * 4;
            if (list_end > row_end) {
                ++scan;
                continue;
            }
            for (std::uint32_t hash_index = 0; hash_index < count2; ++hash_index) {
                const std::uint32_t value = read_u32(data, scan + 11 + hash_index * 4);
                if (value && seen_prefab_hashes.insert(value).second) record.prefab_hashes.push_back(value);
            }
            scan = list_end;
        }
        if (prefab_names != nullptr) {
            record.prefab_hashes.clear();
            seen_prefab_hashes.clear();
            for (size_t cursor = std::min(scan_base, row_end); cursor + 4 <= row_end; ++cursor) {
                const auto value = read_u32(data, cursor);
                if (prefab_names->count(value) && seen_prefab_hashes.insert(value).second) record.prefab_hashes.push_back(value);
            }
        }
        if (exact_icon_paths != nullptr) {
            for (size_t cursor = std::min(scan_base, row_end); cursor + 4 <= row_end; ++cursor) {
                const auto found = exact_icon_paths->find(read_u32(data, cursor));
                if (found != exact_icon_paths->end()) add_unique(record.icon_paths, found->second);
            }
        }
        if (!icon_hashes.empty()) {
            for (size_t cursor = row_start; cursor + 4 <= row_end; ++cursor) {
                const std::uint32_t value = read_u32(data, cursor);
                auto found = icon_hashes.find(value);
                if (found != icon_hashes.end()
                    && item_icon_model_reference_is_compatible(record.internal_name, record.display_name, found->second)) {
                    add_unique(record.model_stems, found->second);
                }
            }
        }
        bool equip_field = rows[index].indexed_3840 && has_indexed_item_prefix(data, row_start, row_end, item_id, record.test_memo);
        if (equip_field) {
            record.game_category = read_u16(data, row_start + 111);
            record.item_type = static_cast<unsigned char>(data[row_start + 51]);
            record.housing_only = data[row_start + 26] != 0;
            const auto slot = read_u32(data, row_start + 81);
            auto found = equip_types.find(slot);
            if (found != equip_types.end()) record.equip_type = found->second;
            if (slot) record.wearer_mask = indexed_wearers(data, row_start + 188, row_end);
        }
        for (size_t cursor = row_start; !equip_field && cursor + 13 <= row_end; ++cursor) {
            if (static_cast<unsigned char>(data[cursor]) != 7 || static_cast<unsigned char>(data[cursor + 1]) != 0x70
                || data[cursor + 2] || data[cursor + 3] || data[cursor + 4]) continue;
            const auto length = read_u32(data, cursor + 9);
            const size_t end = cursor + 13 + length;
            if (length > 0 && length <= 64 && end + 8 <= row_end && read_u32(data, end) == 0) {
                auto found = equip_types.find(read_u32(data, end + 4));
                if (found != equip_types.end()) record.equip_type = found->second;
                equip_field = true;
            }
            break;
        }
        if (!equip_field && !equip_types.empty()) {
            std::vector<std::string> candidates;
            for (size_t cursor = row_start; cursor + 4 <= row_end && candidates.size() < 2; ++cursor) {
                auto found = equip_types.find(read_u32(data, cursor));
                if (found != equip_types.end()) add_unique(candidates, found->second);
            }
            if (candidates.size() == 1) record.equip_type = candidates.front();
        }
        items.push_back(std::move(record));
    }
    return items;
}

std::vector<NativeItemRecord> parse_iteminfo_bin(
    const std::vector<char>& data,
    const std::map<std::string, std::map<std::string, std::string>>& loc_tables,
    const std::map<std::uint32_t, std::string>& icon_hashes
) {
    static const unsigned char marker[] = {0x00,0x01,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x07,0x70,0x00,0x00,0x00};
    std::vector<NativeItemRecord> items;
    std::set<int> seen_ids;
    size_t idx = 0;
    while (idx + sizeof(marker) < data.size()) {
        auto it = std::search(data.begin() + static_cast<std::ptrdiff_t>(idx), data.end(), std::begin(marker), std::end(marker));
        if (it == data.end()) break;
        const size_t pos = static_cast<size_t>(std::distance(data.begin(), it));
        idx = pos + sizeof(marker);
        size_t name_start = pos;
        while (name_start > 0 && static_cast<unsigned char>(data[name_start - 1]) >= 0x21 && static_cast<unsigned char>(data[name_start - 1]) <= 0x7E) {
            --name_start;
            if (pos - name_start > 150) break;
        }
        if (pos - name_start < 3 || name_start < 8) continue;
        std::string name(data.begin() + static_cast<std::ptrdiff_t>(name_start), data.begin() + static_cast<std::ptrdiff_t>(pos));
        if (!std::isalpha(static_cast<unsigned char>(name[0]))) continue;
        if (!std::all_of(name.begin(), name.end(), [](unsigned char ch) { return std::isalnum(ch) || ch == '_'; })) continue;
        const std::uint32_t name_len = read_u32(data, name_start - 4);
        const std::uint32_t item_id = read_u32(data, name_start - 8);
        if (!(name_len == name.size() || name_len == name.size() + 1)) continue;
        if (item_id < 100 || item_id > 100000000 || seen_ids.count(static_cast<int>(item_id))) continue;
        seen_ids.insert(static_cast<int>(item_id));
        const auto next_it = std::search(data.begin() + static_cast<std::ptrdiff_t>(idx), data.end(), std::begin(marker), std::end(marker));
        const size_t next_pos = next_it == data.end() ? data.size() : static_cast<size_t>(std::distance(data.begin(), next_it));
        const auto localization_ids = iteminfo_localization_id_candidates(data, pos, sizeof(marker), next_pos);
        std::string loc_id;
        for (const std::string& candidate : localization_ids) {
            const bool has_name = std::any_of(loc_tables.begin(), loc_tables.end(), [&](const auto& table) {
                auto found = table.second.find(candidate);
                return found != table.second.end() && !found->second.empty();
            });
            if (has_name) {
                loc_id = candidate;
                break;
            }
        }
        if (loc_id.empty() && !localization_ids.empty()) loc_id = localization_ids.front();
        NativeItemRecord record;
        record.item_id = static_cast<int>(item_id);
        record.internal_name = name;
        std::set<std::string> seen_names;
        if (!loc_id.empty()) {
            for (const auto& table : loc_tables) {
                auto found = table.second.find(loc_id);
                if (found != table.second.end() && !found->second.empty()) {
                    const std::string key = lower_copy(found->second);
                    if (!seen_names.count(key)) {
                        record.localized_names.push_back(found->second);
                        seen_names.insert(key);
                    }
                }
            }
            auto eng_table = loc_tables.find("eng");
            if (eng_table != loc_tables.end()) {
                auto found = eng_table->second.find(loc_id);
                if (found != eng_table->second.end()) record.display_name = found->second;
            }
        }

        const size_t search_end = std::min(next_pos, pos + 800);
        std::set<std::uint32_t> seen_prefab_hashes;
        size_t scan = pos + sizeof(marker);
        while (scan + 15 < search_end && record.prefab_hashes.size() < 128) {
            const unsigned char list_marker = static_cast<unsigned char>(data[scan]);
            if (list_marker != 0x0E && list_marker != 0x0F && list_marker != 0x10) {
                ++scan;
                continue;
            }
            const std::uint32_t count1 = read_u32(data, scan + 3);
            const std::uint32_t count2 = read_u32(data, scan + 7);
            if (!(count1 > 0 && count1 <= 32 && count2 > 0 && count2 <= 32)) {
                ++scan;
                continue;
            }
            const size_t list_end = scan + 11 + static_cast<size_t>(count2) * 4;
            if (list_end > search_end) {
                ++scan;
                continue;
            }
            for (std::uint32_t hash_index = 0; hash_index < count2; ++hash_index) {
                const std::uint32_t value = read_u32(data, scan + 11 + hash_index * 4);
                if (value && seen_prefab_hashes.insert(value).second) record.prefab_hashes.push_back(value);
            }
            scan = list_end;
        }
        if (!icon_hashes.empty()) {
            const size_t icon_end = std::min({data.size(), next_pos, pos + 2500});
            for (size_t scan = pos; scan + 4 <= icon_end; ++scan) {
                const std::uint32_t value = read_u32(data, scan);
                auto found = icon_hashes.find(value);
                if (found != icon_hashes.end() && item_icon_model_reference_is_compatible(name, record.display_name, found->second)) {
                    add_unique(record.model_stems, found->second);
                }
            }
        }
        items.push_back(std::move(record));
    }
    return items;
}

std::map<std::string, std::vector<std::string>> build_icon_path_index(const std::vector<Entry>& entries) {
    std::map<std::string, std::vector<std::string>> index;
    static const std::vector<std::string> prefixes = {"itemicon_prefab_", "itemicon_", "icon_prefab_", "icon_"};
    for (const Entry& entry : entries) {
        const std::string lower_path = lower_copy(slash_copy(entry.path));
        if (extension_for(lower_path) != ".dds") continue;
        const std::string stem = stem_for_path(lower_path);
        if (stem == "itemicon_prefab_cd_t9999_empty") continue;
        if (lower_path.find("itemicon") == std::string::npos && std::none_of(prefixes.begin(), prefixes.end(), [&](const std::string& p) { return starts_with(stem, p); })) continue;
        std::string model_stem;
        for (const std::string& prefix : prefixes) {
            if (starts_with(stem, prefix)) {
                model_stem = normalize_icon_model_stem(stem.substr(prefix.size()));
                break;
            }
        }
        if (model_stem.empty()) {
            const size_t cd_pos = stem.find("cd_");
            if (cd_pos != std::string::npos) model_stem = normalize_icon_model_stem(stem.substr(cd_pos));
        }
        for (const std::string& key : model_candidate_bases(model_stem)) add_unique(index[key], slash_copy(entry.path));
    }
    return index;
}

std::string canonical_material_tag(std::string value) {
    value = lower_copy(value);
    std::string compact;
    for (unsigned char ch : value) if (std::isalnum(ch)) compact.push_back(static_cast<char>(ch));
    static const std::vector<std::pair<std::string, std::string>> aliases = {
        {"cloth", "cloth"}, {"cloths", "cloth"}, {"fabric", "cloth"}, {"leather", "leather"}, {"hide", "leather"},
        {"metal", "metal"}, {"iron", "metal"}, {"steel", "metal"}, {"wood", "wood"}, {"stone", "stone"},
        {"fur", "fur"}, {"hair", "hair"}, {"skin", "skin"}, {"bone", "bone"}, {"glass", "glass"},
        {"rope", "rope"}, {"crystal", "crystal"}, {"water", "water"}, {"dirt", "dirt"}, {"grass", "grass"}
    };
    for (const auto& alias : aliases) if (compact.find(alias.first) != std::string::npos) return alias.second;
    return {};
}

std::map<std::string, std::vector<std::string>> parse_material_index(const std::vector<char>& data) {
    std::map<std::string, std::vector<std::string>> index;
    std::vector<std::string> record_values;
    auto model_asset_path = [](std::string value) {
        value = slash_copy(value);
        const std::string lower = lower_copy(value);
        for (const std::string& suffix : {".pamlod", ".prefab", ".pac", ".pam"}) {
            const size_t pos = lower.find(suffix);
            if (pos != std::string::npos && lower.substr(0, pos + suffix.size()).find('/') != std::string::npos) {
                return value.substr(0, pos + suffix.size());
            }
        }
        return std::string();
    };
    auto flush = [&](const std::string& path) {
        const std::string normalized_path = model_asset_path(path);
        if (normalized_path.empty()) return;
        std::vector<std::string> tags;
        for (const std::string& value : record_values) add_unique(tags, canonical_material_tag(value));
        add_unique(tags, canonical_material_tag(normalized_path));
        if (tags.empty()) return;
        const std::string basename = lower_copy(basename_for(normalized_path));
        const std::string stem = stem_for_path(normalized_path);
        for (const std::string& key : {lower_copy(normalized_path), basename, stem}) {
            for (const std::string& tag : tags) add_unique(index[key], tag);
        }
    };
    size_t pos = 0;
    while (pos + 8 <= data.size()) {
        const std::uint32_t slen = read_u32(data, pos);
        if (slen >= 3 && slen <= 260 && pos + 4 + slen <= data.size()) {
            std::string text(data.begin() + static_cast<std::ptrdiff_t>(pos + 4), data.begin() + static_cast<std::ptrdiff_t>(pos + 4 + slen));
            while (!text.empty() && text.back() == '\0') text.pop_back();
            const std::string path = model_asset_path(text);
            if (!path.empty()) {
                flush(path);
                record_values.clear();
            } else if (!text.empty()) {
                record_values.push_back(text);
                if (record_values.size() > 48) record_values.erase(record_values.begin(), record_values.begin() + 16);
            }
            pos += 4 + slen;
            continue;
        }
        ++pos;
    }
    return index;
}

std::map<std::uint32_t, std::string> build_model_hash_table(const std::vector<Entry>& entries) {
    std::map<std::uint32_t, std::string> table;
    static const std::vector<std::string> suffixes = {
        "", "_in", "_l", "_r", "_u", "_s", "_t", "_c", "_d", "_index01", "_index02", "_index03",
        "_index01_l", "_index01_r", "_index02_l", "_index02_r", "_index03_l", "_index03_r", "_sub01", "_sub02", "_sub03"
    };
    for (const Entry& entry : entries) {
        const std::string lower_path = lower_copy(slash_copy(entry.path));
        const std::string ext = extension_for(lower_path);
        if (!(ext == ".prefab" || ext == ".pac" || ext == ".pact")) continue;
        const std::string base = stem_for_path(lower_path);
        for (const std::string& candidate_base : model_candidate_bases(base)) {
            for (const std::string& suffix : suffixes) {
                const std::string name = candidate_base + suffix;
                table.emplace(hashlittle_bytes(name, 0xC5EDE), name);
            }
        }
    }
    return table;
}

std::string json_string_array(const std::vector<std::string>& values) {
    std::ostringstream out;
    out << "[";
    for (size_t i = 0; i < values.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(values[i]) << "\"";
    }
    out << "]";
    return out.str();
}

std::string json_u32_array(const std::vector<std::uint32_t>& values) {
    std::ostringstream out;
    out << "[";
    for (size_t i = 0; i < values.size(); ++i) {
        if (i) out << ",";
        out << values[i];
    }
    out << "]";
    return out.str();
}

void append_map_json(std::ostringstream& out, const std::map<std::string, std::string>& rows) {
    out << "[";
    bool first = true;
    for (const auto& row : rows) {
        if (!first) out << ",";
        first = false;
        out << "[\"" << json_escape(row.first) << "\",\"" << json_escape(row.second) << "\"]";
    }
    out << "]";
}

int run_item_index_job(
    const fs::path& entries_path,
    const fs::path& work_dir,
    const fs::path& report_path,
    bool include_items = true
) {
    try {
        std::vector<Entry> entries = read_entries_tsv(entries_path);
        std::vector<fs::path> datasets{work_dir};
        if (fs::is_directory(cdmw::long_path(work_dir / "dlc"))) {
            std::vector<fs::path> dlc;
            for (const auto& item : fs::directory_iterator(cdmw::long_path(work_dir / "dlc")))
                if (item.is_directory() && fs::is_regular_file(cdmw::long_path(item.path() / "iteminfo.bin"))) dlc.push_back(item.path());
            std::sort(dlc.begin(), dlc.end());
            datasets.insert(datasets.end(), dlc.begin(), dlc.end());
        }
        std::map<std::string, std::map<std::string, std::string>> loc_tables;
        for (const auto& dataset : datasets) {
        for (const std::string& lang : {"kor","eng","jpn","tur","spa-es","spa-mx","fre","ger","ita","pol","por-br","zho-tw","zho-cn","ara"}) {
            const std::string filename = "loc_" + lang + ".bin";
            try {
                const auto data = decode_paloc_container(read_binary_if_exists(dataset / filename));
                if (!data.empty()) for (const auto& row : parse_localization_bin(data)) loc_tables[lang][row.first] = row.second;
            } catch (const std::exception& exc) {
                throw std::runtime_error(filename + ": " + exc.what());
            }
        }
        }
        std::map<std::uint32_t, std::string> icon_hashes, prefab_names, equip_types, exact_icon_paths;
        std::map<std::string, std::vector<std::string>> material_index;
        bool has_string_header = false;
        for (const auto& dataset : datasets) {
            const auto strings = read_binary_if_exists(dataset / "stringinfo.bin");
            const auto header = read_binary_if_exists(dataset / "stringinfo_header.bin");
            for (const auto& row : parse_stringinfo_hashes(strings, header.empty() ? nullptr : &header))
                icon_hashes[row.first] = row.second;
            if (!header.empty()) {
                has_string_header = true;
                for (const auto& row : parse_asset_stringinfo(strings, header, entries)) prefab_names[row.first] = row.second;
                for (const auto& row : parse_asset_stringinfo(strings, header, entries, true)) exact_icon_paths[row.first] = row.second;
            }
            for (const auto& row : parse_equiptypeinfo(read_binary_if_exists(dataset / "equiptypeinfo.bin"),
                    read_binary_if_exists(dataset / "equiptypeinfo_header.bin"))) equip_types[row.first] = row.second;
            for (const auto& row : parse_material_index(read_binary_if_exists(dataset / "partprefabdyeslotinfo.bin")))
                material_index[row.first] = row.second;
        }
        std::vector<NativeItemRecord> items;
        std::map<int, size_t> item_positions;
        std::set<int> base_item_ids;
        for (const auto& dataset : datasets) {
            const auto data = read_binary_if_exists(dataset / "iteminfo.bin");
            const auto header = read_binary_if_exists(dataset / "iteminfo_header.bin");
            bool resolved = false;
            auto rows = header.empty() ? std::vector<NativeItemRecord>()
                : parse_iteminfo_rows(data, header, loc_tables, icon_hashes, equip_types, resolved,
                    has_string_header ? &prefab_names : nullptr, has_string_header ? &exact_icon_paths : nullptr);
            if (!resolved) {
                if (dataset != work_dir) throw std::runtime_error("DLC ItemInfo row directory is unsupported: " + utf8_text(dataset));
                rows = parse_iteminfo_bin(data, loc_tables, icon_hashes);
            }
            for (auto& row : rows) {
                if (dataset == work_dir) base_item_ids.insert(row.item_id);
                row.is_dlc = dataset != work_dir && !base_item_ids.count(row.item_id);
                const auto found = item_positions.find(row.item_id);
                if (found != item_positions.end()) items[found->second] = std::move(row);
                else {
                    item_positions[row.item_id] = items.size();
                    items.push_back(std::move(row));
                }
            }
        }
        const auto icon_index = build_icon_path_index(entries);
        const auto hash_table = build_model_hash_table(entries);
        std::map<std::string, std::string> aliases;
        std::map<std::string, std::string> display_names;
        std::map<std::string, std::string> exact_display_names;
        std::map<std::string, std::string> related_display_names;

        auto add_display = [](std::map<std::string, std::string>& rows, const std::string& key, const std::string& value) {
            if (key.empty() || value.empty()) return;
            auto found = rows.find(key);
            if (found == rows.end()) rows[key] = value;
            else if ((" / " + found->second + " / ").find(" / " + value + " / ") == std::string::npos)
                found->second += " / " + value;
        };
        auto add_alias = [](std::map<std::string, std::string>& rows, const std::string& key, const std::string& value) {
            if (key.empty() || value.empty()) return;
            auto found = rows.find(key);
            if (found == rows.end()) rows[key] = value;
            else found->second += " " + value;
        };

        std::set<std::string> archived_prefabs;
        for (const auto& entry : entries)
            if (extension_for(entry.path) == ".prefab") archived_prefabs.insert(lower_copy(stem_for_path(entry.path)));
        std::vector<NativeItemRecord> linked_items;
        for (NativeItemRecord& item : items) {
            // An explicit inventory icon can identify a related prefab even when
            // the item's equipped geometry is selected by another game table.
            for (const auto& icon : item.icon_paths) {
                const auto stem = lower_copy(stem_for_path(icon));
                const std::string prefix = "itemicon_prefab_";
                if (starts_with(stem, prefix)) {
                    const auto model = stem.substr(prefix.size());
                    if (archived_prefabs.count(model)) add_unique(item.model_stems, model);
                }
            }
            std::vector<std::string> exact_models;
            std::vector<std::string> related_models = item.model_stems;
            for (std::uint32_t hash : item.prefab_hashes) {
                auto actual = prefab_names.find(hash);
                if (actual != prefab_names.end()) add_unique(exact_models, actual->second);
                else {
                    auto found = hash_table.find(hash);
                    if (found != hash_table.end()) add_unique(exact_models, found->second);
                }
            }
            for (const std::string& resolved : exact_models) {
                add_unique(item.model_stems, resolved);
                for (const std::string& key : model_candidate_bases(resolved)) {
                    auto icons = icon_index.find(key);
                    if (icons != icon_index.end()) for (const std::string& icon : icons->second) add_unique(item.icon_paths, icon);
                }
            }
            for (const std::string& resolved : related_models) {
                for (const std::string& key : model_candidate_bases(resolved)) {
                    auto icons = icon_index.find(key);
                    if (icons != icon_index.end()) for (const std::string& icon : icons->second) add_unique(item.icon_paths, icon);
                }
            }
            for (const auto& pair : {std::make_pair(exact_models, std::string("exact")), std::make_pair(related_models, std::string("related"))}) {
                for (const std::string& resolved : pair.first) {
                    const std::string base = strip_model_variant_suffix(resolved);
                    if (base.empty()) continue;
                    const std::string pac_name = base + ".pac";
                    add_unique(item.pac_files, pac_name);
                    std::string terms = lower_copy(item.display_name + " " + item.internal_name + " " + base + " " + pac_name + " " + resolved);
                    for (const std::string& name : item.localized_names) terms += " " + lower_copy(name);
                    add_alias(aliases, base, terms);
                    if (!item.display_name.empty()) {
                        add_display(display_names, base, item.display_name);
                        if (pair.second == "exact") add_display(exact_display_names, normalize_icon_model_stem(resolved), item.display_name);
                        else add_display(related_display_names, base, item.display_name);
                    }
                }
            }
            for (const std::string& model : item.pac_files) {
                for (const std::string& key : model_candidate_bases(stem_for_path(model))) {
                    auto found = material_index.find(key);
                    if (found != material_index.end()) for (const std::string& tag : found->second) add_unique(item.material_tags, tag);
                }
            }
            if (!item.material_tags.empty()) {
                std::string material_terms;
                for (const std::string& tag : item.material_tags) material_terms += " " + tag;
                for (const std::string& model : item.pac_files) add_alias(aliases, strip_model_variant_suffix(stem_for_path(model)), material_terms);
            }
            linked_items.push_back(std::move(item));
        }

        std::ostringstream out;
        out << "{\"status\":\"ok\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
            << ",\"catalog_schema\":4,\"items\":[";
        for (size_t i = 0; include_items && i < linked_items.size(); ++i) {
            const auto& item = linked_items[i];
            if (i) out << ",";
            out << "{\"item_id\":" << item.item_id
                << ",\"is_dlc\":" << (item.is_dlc ? "true" : "false")
                << ",\"internal_name\":\"" << json_escape(item.internal_name)
                << "\",\"display_name\":\"" << json_escape(item.display_name)
                << "\",\"description\":\"" << json_escape(item.description)
                << "\",\"equip_type\":\"" << json_escape(item.equip_type)
                << "\",\"game_category\":" << item.game_category
                << ",\"item_type\":" << item.item_type
                << ",\"housing_only\":" << (item.housing_only ? "true" : "false")
                << ",\"test_memo\":" << (item.test_memo ? "true" : "false")
                << ",\"wearer_mask\":" << item.wearer_mask
                << ",\"localized_names\":" << json_string_array(item.localized_names)
                << ",\"prefab_hashes\":" << json_u32_array(item.prefab_hashes)
                << ",\"model_stems\":" << json_string_array(item.model_stems)
                << ",\"pac_files\":" << json_string_array(item.pac_files)
                << ",\"icon_paths\":" << json_string_array(item.icon_paths)
                << ",\"material_tags\":" << json_string_array(item.material_tags)
                << "}";
        }
        out << "],\"model_base_aliases\":";
        append_map_json(out, aliases);
        out << ",\"model_base_display_names\":";
        append_map_json(out, display_names);
        out << ",\"model_base_exact_display_names\":";
        append_map_json(out, exact_display_names);
        out << ",\"model_base_related_display_names\":";
        append_map_json(out, related_display_names);
        out << ",\"item_count\":" << linked_items.size()
            << ",\"model_hash_count\":" << hash_table.size()
            << ",\"icon_path_key_count\":" << icon_index.size()
            << ",\"material_key_count\":" << material_index.size()
            << "}";
        write_text(report_path, out.str());
        return 0;
    } catch (const std::exception& exc) {
        write_text(report_path, std::string("{\"status\":\"error\",\"backend\":\"") + kBackend + "\",\"message\":\"" + json_escape(exc.what()) + "\"}");
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

int run_path_checksum_job(const fs::path& job_path, const fs::path& result_path) {
    // Data-only length-prefixed UTF-8 strings, never filesystem paths to open.
    // Reuse the same PA lookup3 implementation and seed as archive checksums.
    std::ifstream input(cdmw::long_path(job_path), std::ios::binary);
    const std::string magic("CDPH\x01\0\0\0", 8);
    char header[8];
    if (!input.read(header, 8) || std::string(header, 8) != magic)
        throw std::runtime_error("invalid path checksum job header");
    auto read_size = [&]() {
        unsigned char bytes[4];
        if (!input.read(reinterpret_cast<char*>(bytes), 4))
            throw std::runtime_error("truncated path checksum job");
        return static_cast<std::uint32_t>(bytes[0]) | (static_cast<std::uint32_t>(bytes[1]) << 8)
            | (static_cast<std::uint32_t>(bytes[2]) << 16) | (static_cast<std::uint32_t>(bytes[3]) << 24);
    };
    const auto count = read_size();
    if (count > 4194304) throw std::runtime_error("path checksum count exceeds limit");
    std::ofstream output(cdmw::long_path(result_path), std::ios::binary | std::ios::trunc);
    if (!output) throw std::runtime_error("cannot write path checksum result");
    auto write_u32 = [&](std::uint32_t value) {
        char bytes[4];
        for (int i = 0; i < 4; ++i) bytes[i] = static_cast<char>(value >> (8 * i));
        output.write(bytes, 4);
    };
    output.write(magic.data(), magic.size());
    write_u32(count);
    std::uint64_t total = 0;
    for (std::uint32_t i = 0; i < count; ++i) {
        const auto length = read_size();
        total += length;
        if (length > 32768 || total > 512ull * 1024 * 1024)
            throw std::runtime_error("path checksum input exceeds limit");
        std::string path(length, '\0');
        if (!input.read(path.data(), length)) throw std::runtime_error("truncated path checksum input");
        write_u32(hashlittle_bytes(path, 0x000C5EDEu));
    }
    if (input.peek() != std::char_traits<char>::eof()) throw std::runtime_error("trailing path checksum input");
    output.close();
    if (!output) throw std::runtime_error("incomplete path checksum output");
    return 0;
}

int run_checksum_job(const fs::path& job_path, const fs::path& report_path) {
    try {
        const std::string job = read_text(job_path);
        std::vector<std::string> files;
        size_t pos = job.find("\"files\"");
        if (pos != std::string::npos) {
            pos = job.find('[', pos);
            const size_t end = pos == std::string::npos ? std::string::npos : job.find(']', pos);
            while (pos != std::string::npos && end != std::string::npos) {
                const size_t open = job.find('"', pos + 1);
                if (open == std::string::npos || open > end) break;
                size_t close = 0;
                files.push_back(read_json_string(job, open, close));
                if (close >= job.size()) break;
                pos = close;
            }
        }
        std::ostringstream out;
        out << "{\"status\":\"ok\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol << ",\"files\":[";
        for (size_t i = 0; i < files.size(); ++i) {
            std::uint64_t size = 0;
            const std::uint32_t checksum = hashlittle_file(utf8_path(files[i]), size);
            if (i) out << ",";
            out << "{\"path\":\"" << json_escape(files[i]) << "\",\"checksum\":" << checksum << ",\"size\":" << size << "}";
        }
        out << "]}";
        write_text(report_path, out.str());
        return 0;
    } catch (const std::exception& exc) {
        std::ostringstream out;
        out << "{\"status\":\"error\",\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
            << ",\"error\":\"" << json_escape(exc.what()) << "\"}";
        write_text(report_path, out.str());
        return 2;
    }
}

int run_entry_read_job(const fs::path& job_path, const fs::path& output_path, const fs::path& report_path) {
    try {
        const std::string job = read_text(job_path);
        const fs::path paz_file = utf8_path(find_string_value(job, "paz_file"));
        const std::string virtual_path = find_string_value(job, "path");
        const std::uint64_t offset = static_cast<std::uint64_t>(find_int_value(job, "offset", 0));
        const std::uint64_t comp_size = static_cast<std::uint64_t>(find_int_value(job, "comp_size", 0));
        const std::uint64_t orig_size = static_cast<std::uint64_t>(find_int_value(job, "orig_size", 0));
        const std::uint32_t flags = static_cast<std::uint32_t>(find_int_value(job, "flags", 0));
        const bool compressed = comp_size != orig_size;
        const bool encrypted = ((flags >> 4u) & 0x0Fu) != 0u;
        if (compressed || encrypted) {
            std::ostringstream out;
            out << "{\"status\":\"unsupported\",\"supported\":false,\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
                << ",\"path\":\"" << json_escape(virtual_path) << "\",\"fallback_reason\":\"";
            if (encrypted) out << "encrypted archive entries stay on Python fallback";
            else out << "compressed archive entries stay on Python fallback";
            out << "\",\"compression_type\":" << (flags & 0x0Fu) << ",\"encrypted\":" << (encrypted ? "true" : "false") << "}";
            write_text(report_path, out.str());
            return 0;
        }
        if (orig_size == 0) throw std::runtime_error("entry has zero original size");
        std::ifstream in(cdmw::long_path(paz_file), std::ios::binary);
        if (!in) throw std::runtime_error("could not open PAZ " + utf8_text(paz_file));
        in.seekg(static_cast<std::streamoff>(offset), std::ios::beg);
        std::vector<char> data(static_cast<size_t>(orig_size));
        in.read(data.data(), static_cast<std::streamsize>(data.size()));
        if (static_cast<size_t>(in.gcount()) != data.size()) throw std::runtime_error("PAZ entry payload is truncated");
        if (!output_path.parent_path().empty()) fs::create_directories(cdmw::long_path(output_path.parent_path()));
        std::ofstream out_file(cdmw::long_path(output_path), std::ios::binary | std::ios::trunc);
        if (!out_file) throw std::runtime_error("could not write entry output");
        out_file.write(data.data(), static_cast<std::streamsize>(data.size()));
        std::ostringstream out;
        out << "{\"status\":\"ok\",\"supported\":true,\"backend\":\"" << kBackend << "\",\"protocol\":" << kProtocol
            << ",\"path\":\"" << json_escape(virtual_path) << "\",\"output_path\":\"" << json_escape(utf8_text(output_path))
            << "\",\"bytes_written\":" << data.size() << ",\"decompressed\":false,\"note\":\"NativeRaw\"}";
        write_text(report_path, out.str());
        return 0;
    } catch (const std::exception& exc) {
        write_text(report_path, std::string("{\"status\":\"error\",\"supported\":false,\"backend\":\"") + kBackend + "\",\"message\":\"" + json_escape(exc.what()) + "\",\"fallback_reason\":\"native entry read failed\"}");
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

} // namespace

#ifdef _WIN32
// Wide arguments: a path in the ANSI code page loses any character outside it.
int wmain(int argc, wchar_t** wide_argv) {
    std::vector<std::string> text;
    std::vector<fs::path> paths;
    for (int index = 0; index < argc; ++index) {
        paths.emplace_back(wide_argv[index]);
        std::string word;  // only the command word is compared as text
        for (const wchar_t* c = wide_argv[index]; *c; ++c) word.push_back(*c < 128 ? static_cast<char>(*c) : '?');
        text.push_back(word);
    }
    struct Args {
        const std::vector<std::string>& text;
        const std::vector<fs::path>& paths;
        std::string operator[](int index) const { return text[static_cast<size_t>(index)]; }
    } argv{text, paths};
    auto arg_path = [&](int index) { return paths[static_cast<size_t>(index)]; };
#else
int main(int argc, char** argv) {
    auto arg_path = [&](int index) { return fs::path(argv[index]); };
#endif
    try {
        if (argc >= 2 && std::string(argv[1]) == "--version") {
            std::cout << "cdmw-archive-accelerator protocol=" << kProtocol << "\n";
            return 0;
        }
        if (argc >= 4 && std::string(argv[1]) == "scan-job") {
            return run_scan_job(arg_path(2), arg_path(3));
        }
        if (argc >= 4 && std::string(argv[1]) == "browser-state-job") {
            return run_browser_state_job(arg_path(2), arg_path(3));
        }
        if (argc >= 4 && std::string(argv[1]) == "derived-index-job") {
            fs::path progress_path;
            if (argc >= 5) progress_path = arg_path(4);
            return run_derived_index_job(arg_path(2), arg_path(3), progress_path);
        }
        if (argc >= 5 && std::string(argv[1]) == "item-index-job") {
            return run_item_index_job(arg_path(2), arg_path(3), arg_path(4));
        }
        if (argc >= 5 && std::string(argv[1]) == "item-name-map-job") {
            return run_item_index_job(arg_path(2), arg_path(3), arg_path(4), false);
        }
        if (argc >= 4 && std::string(argv[1]) == "checksum-job") {
            return run_checksum_job(arg_path(2), arg_path(3));
        }
        if (argc >= 4 && std::string(argv[1]) == "path-checksum-job") {
            return run_path_checksum_job(arg_path(2), arg_path(3));
        }
        if (argc >= 5 && std::string(argv[1]) == "entry-read-job") {
            return run_entry_read_job(arg_path(2), arg_path(3), arg_path(4));
        }
        std::cerr << "usage: cdmw-archive-accelerator --version | scan-job <job.json> <report.json> [progress.json] | browser-state-job <job.json> <report.json> [progress.json] | derived-index-job <entries.tsv> <report.json> [progress.json] | item-index-job <entries.tsv> <work-dir> <report.json> | item-name-map-job <entries.tsv> <work-dir> <report.json> | entry-read-job <job.json> <output.bin> <report.json> | checksum-job <job.json> <report.json> | path-checksum-job <paths.bin> <checksums.bin>\n";
        return 1;
    } catch (const std::exception& exc) {
        std::cerr << exc.what() << "\n";
        return 2;
    }
}
