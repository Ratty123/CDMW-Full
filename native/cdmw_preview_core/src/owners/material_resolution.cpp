// The archive entry, and for a prepared DDS its own bytes: a file DMM serves for
// the same entry must never share the archive's cache file.
static std::string native_dds_cache_identity(const ArchiveEntryRef& ref) {
    std::string identity =
        "native_dds_v" + std::to_string(kNativeDdsExtractionVersion) + "|"
        + path_utf8(ref.pamt_path) + "|" + ref.path + "|" + std::to_string(ref.offset) + "|"
        + std::to_string(ref.comp_size) + "|" + std::to_string(ref.orig_size);
    if (!ref.prepared_path.empty()) {
        identity += "|prepared:" + ref.prepared_sha256 + "|" + std::to_string(ref.prepared_size);
        if (ref.prepared_sha256.empty()) {
            std::error_code ec;
            const auto stamp = fs::last_write_time(native_file_path(ref.prepared_path), ec);
            identity += "|" + path_utf8(ref.prepared_path) + "|"
                + (ec ? std::string("missing") : std::to_string(stamp.time_since_epoch().count()));
        }
    }
    return identity;
}

static std::string extracted_dds_path_for_entry(
    const ArchiveEntryRef& ref,
    const fs::path& cache_root,
    std::vector<std::string>& notes
) {
    if (ref.path.empty() || ref.extension != ".dds") return "";
    const bool prepared_ref = !ref.prepared_path.empty();
    if (prepared_ref) {
        // A prepared DDS (a file DMM serves, an edited texture) need not be the
        // archive entry's size: an upscale or recompression is larger or smaller.
        try {
            const fs::path prepared = ref.prepared_path;
            if (fs::is_regular_file(native_file_path(prepared))) {
                const auto prepared_size = fs::file_size(native_file_path(prepared));
                const bool size_matches = ref.prepared_size >= 0
                    ? prepared_size == static_cast<std::uint64_t>(ref.prepared_size)
                    : (ref.orig_size == 0 || prepared_size == ref.orig_size);
                if (prepared_size >= 128 && size_matches) {
                    std::ifstream in(native_file_path(prepared), std::ios::binary);
                    char magic[4] = {};
                    in.read(magic, sizeof(magic));
                    if (in.gcount() == 4 && std::memcmp(magic, "DDS ", 4) == 0) {
                        record_preview_decoded_dependency(ref);
                        return path_utf8(fs::absolute(prepared));
                    }
                }
            }
        } catch (...) {
        }
    }
    if (ref.compressed() && ref.comp_size != ref.orig_size) {
        // Partial DDS entries are reconstructed with PATHC before reaching this cache.
        // The cache key includes the native extraction version to avoid stale padded DDS.
    }
    const std::string identity = native_dds_cache_identity(ref);
    const fs::path out_path = cache_root / "dds" / (hex64(fnv1a64(identity)) + "_" + safe_filename(ref.basename));
    // A prepared DDS smaller than the archive entry is padded below like a sparse one.
    const std::uint64_t expected_size = prepared_ref && ref.prepared_size >= 0
        ? std::max<std::uint64_t>(static_cast<std::uint64_t>(ref.prepared_size), ref.orig_size)
        : (ref.orig_size > 0 ? ref.orig_size : ref.comp_size);
    if (expected_size > 0) {
        try {
            if (fs::is_regular_file(native_file_path(out_path)) && fs::file_size(native_file_path(out_path)) == expected_size) {
                std::ifstream cached(native_file_path(out_path), std::ios::binary);
                char magic[4] = {};
                cached.read(magic, sizeof(magic));
                if (cached.gcount() == 4 && std::string(magic, magic + 4) == "DDS ") {
                    return path_utf8(fs::absolute(out_path));
                }
            }
        } catch (...) {
        }
    }
    std::vector<char> data;
    try {
        data = read_archive_ref_decoded_bytes(ref);
    } catch (const std::exception& exc) {
        notes.push_back("DDS read failed:" + ref.basename + ":" + exc.what());
        return "";
    }
    if (data.size() < 4 || std::string(data.data(), data.data() + 4) != "DDS ") {
        notes.push_back("DDS candidate skipped:missing header:" + ref.basename);
        return "";
    }
    if (ref.orig_size > data.size() && data.size() >= 128) {
        data.resize(static_cast<size_t>(ref.orig_size), 0);
        notes.push_back("DDS sparse padded:" + ref.basename);
    }
    try {
        if (!fs::is_regular_file(native_file_path(out_path)) || fs::file_size(native_file_path(out_path)) != data.size()) {
            write_binary(out_path, data);
        }
    } catch (const std::exception& exc) {
        notes.push_back("DDS cache write failed:" + ref.basename + ":" + exc.what());
        return "";
    }
    return path_utf8(fs::absolute(out_path));
}

struct DdsHeaderInfo {
    int width = 0;
    int height = 0;
    std::string format;
};

static std::uint32_t read_u32_le_raw(const std::vector<char>& data, size_t offset) {
    if (offset + 4 > data.size()) return 0;
    const auto* p = reinterpret_cast<const unsigned char*>(data.data() + offset);
    return static_cast<std::uint32_t>(p[0] | (p[1] << 8) | (p[2] << 16) | (p[3] << 24));
}

// A DDS read cache key: the path with its size and write time, because a prepared
// or cached DDS at one path can be replaced by another texture while the helper
// stays open. Empty when the file cannot be read, which is never cached.
static std::string dds_file_cache_key(const std::string& path) {
    if (path.empty()) return "";
    std::error_code ec;
    const fs::path file = native_file_path(utf8_path(path));
    const auto size = fs::file_size(file, ec);
    if (ec) return "";
    const auto stamp = fs::last_write_time(file, ec);
    if (ec) return "";
    return path + "|" + std::to_string(size) + "|" + std::to_string(stamp.time_since_epoch().count());
}

static DdsHeaderInfo inspect_dds_header_file(const std::string& path) {
    static std::map<std::string, DdsHeaderInfo> cache;
    const std::string key = dds_file_cache_key(path);
    auto cached = key.empty() ? cache.end() : cache.find(key);
    if (cached != cache.end()) return cached->second;
    DdsHeaderInfo info;
    std::ifstream in(native_file_path(utf8_path(path)), std::ios::binary);
    if (!in) return info;
    std::vector<char> header(148, 0);
    in.read(header.data(), static_cast<std::streamsize>(header.size()));
    const size_t count = static_cast<size_t>(std::max<std::streamsize>(0, in.gcount()));
    header.resize(count);
    if (header.size() < 128 || std::string(header.data(), header.data() + 4) != "DDS ") return info;
    info.height = static_cast<int>(read_u32_le_raw(header, 12));
    info.width = static_cast<int>(read_u32_le_raw(header, 16));
    if (header.size() >= 88) {
        std::string fourcc(header.data() + 84, header.data() + 88);
        if (fourcc == "DX10" && header.size() >= 132) {
            info.format = "DXGI_" + std::to_string(read_u32_le_raw(header, 128));
        } else {
            info.format = fourcc;
        }
    }
    if (!key.empty() && cache.size() < 4096) {
        cache.emplace(key, info);
    }
    return info;
}

// A file DMM serves in place of an archive DDS, larger or smaller than it, is read
// from its own file, never from or into the archive's cache file.
static void run_prepared_dds_cache_self_test() {
    const fs::path folder = fs::absolute(fs::temp_directory_path()).lexically_normal()
        / ("cdmw_preview_core_prepared_dds_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    fs::create_directories(folder);
    const auto dds = [](std::uint32_t width, std::uint32_t height, size_t size) {
        std::vector<char> data(size, 0);
        std::copy_n("DDS ", 4, data.begin());
        const auto put = [&](size_t offset, std::uint32_t value) {
            for (int i = 0; i < 4; ++i) data[offset + i] = static_cast<char>((value >> (8 * i)) & 0xff);
        };
        put(4, 124);
        put(12, height);
        put(16, width);
        std::copy_n("DXT1", 4, data.begin() + 84);
        return data;
    };
    try {
        ArchiveEntryRef ref;
        ref.path = "character/texture/upscaled.dds";
        ref.basename = "upscaled.dds";
        ref.extension = ".dds";
        ref.pamt_path = folder / "0.pamt";
        ref.comp_size = ref.orig_size = 256;
        const std::string vanilla = native_dds_cache_identity(ref);
        ref.prepared_path = folder / "served" / "upscaled.dds";
        ref.prepared_sha256 = std::string(64, 'a');
        ref.prepared_size = 512;
        const std::string served_a = native_dds_cache_identity(ref);
        ref.prepared_sha256 = std::string(64, 'b');
        if (served_a == vanilla || native_dds_cache_identity(ref) == served_a) {
            throw std::runtime_error("prepared DDS shares a cache identity");
        }
        fs::create_directories(ref.prepared_path.parent_path());
        write_binary(ref.prepared_path, dds(64, 64, 512));
        std::vector<std::string> messages;
        const std::string path = extracted_dds_path_for_entry(ref, folder / "cache", messages);
        if (fs::path(utf8_path(path)).lexically_normal() != fs::absolute(ref.prepared_path).lexically_normal()) {
            throw std::runtime_error("a larger prepared DDS was not read from its own file");
        }
        if (fs::exists(folder / "cache" / "dds")) throw std::runtime_error("a prepared DDS was written to the cache");
        if (inspect_dds_header_file(path).width != 64) throw std::runtime_error("prepared DDS header misread");
        write_binary(ref.prepared_path, dds(32, 32, 384));
        if (inspect_dds_header_file(path).width != 32) throw std::runtime_error("a replaced DDS kept its old header");
    } catch (...) {
        std::error_code ignored;
        fs::remove_all(folder, ignored);
        throw;
    }
    std::error_code ignored;
    fs::remove_all(folder, ignored);
}

// Channel statistics for a packed surface map, read straight from the DDS.
// Classification used to infer metal from the equipment folder a model sits in,
// which called a grimy linen shirt and a velvet dress metal because they live
// under /armor/. The map itself already answers the question, so read it.
struct DdsChannelStatistics {
    bool valid = false;
    float mean_red = 0.0f;
    float mean_green = 0.0f;
    float mean_blue = 0.0f;
    float blue_coverage = 0.0f;   // fraction of texels with blue above one half
};

static void accumulate_bc1_colour_block(
    const unsigned char* block,
    double& red_total,
    double& green_total,
    double& blue_total,
    long long& blue_high,
    long long& texels
) {
    const int c0 = block[0] | (block[1] << 8);
    const int c1 = block[2] | (block[3] << 8);
    int red[4];
    int green[4];
    int blue[4];
    const int endpoints[2] = {c0, c1};
    for (int index = 0; index < 2; ++index) {
        red[index] = ((endpoints[index] >> 11) & 0x1F) * 255 / 31;
        green[index] = ((endpoints[index] >> 5) & 0x3F) * 255 / 63;
        blue[index] = (endpoints[index] & 0x1F) * 255 / 31;
    }
    if (c0 > c1) {
        red[2] = (2 * red[0] + red[1]) / 3;
        green[2] = (2 * green[0] + green[1]) / 3;
        blue[2] = (2 * blue[0] + blue[1]) / 3;
        red[3] = (red[0] + 2 * red[1]) / 3;
        green[3] = (green[0] + 2 * green[1]) / 3;
        blue[3] = (blue[0] + 2 * blue[1]) / 3;
    } else {
        red[2] = (red[0] + red[1]) / 2;
        green[2] = (green[0] + green[1]) / 2;
        blue[2] = (blue[0] + blue[1]) / 2;
        red[3] = 0;
        green[3] = 0;
        blue[3] = 0;
    }
    for (int byte_index = 0; byte_index < 4; ++byte_index) {
        const unsigned char indices = block[4 + byte_index];
        for (int shift = 0; shift < 8; shift += 2) {
            const int selector = (indices >> shift) & 0x03;
            red_total += red[selector];
            green_total += green[selector];
            blue_total += blue[selector];
            if (blue[selector] > 127) ++blue_high;
            ++texels;
        }
    }
}

static DdsChannelStatistics inspect_dds_channel_statistics(const std::string& path) {
    static std::map<std::string, DdsChannelStatistics> cache;
    const std::string key = dds_file_cache_key(path);
    auto cached = key.empty() ? cache.end() : cache.find(key);
    if (cached != cache.end()) return cached->second;
    DdsChannelStatistics stats;
    const DdsHeaderInfo header = inspect_dds_header_file(path);
    const std::string format = lower_copy(header.format);
    // BC1 and BC3 share a colour block; BC3 prefixes eight alpha bytes. Support
    // both legacy FourCC (offset 128) and DX10-header DDS (offset 148: BC1=71/72,
    // BC3=77/78, RGBA8=28/29, BGRA8=87/91). BC7 stays unread unless uncompressed
    // or BC1/BC3 because BC7 block decoding is handled by DirectXTex.
    const bool is_dx10 = format.rfind("dxgi_", 0) == 0;
    const bool bc1 = format == "dxt1" || format == "dxgi_71" || format == "dxgi_72";
    const bool bc3 = format == "dxt5" || format == "dxt4" || format == "dxgi_77" || format == "dxgi_78";
    const bool rgba8 = format == "dxgi_28" || format == "dxgi_29";
    const bool bgra8 = format == "dxgi_87" || format == "dxgi_91";
    const std::streamoff payload_offset = is_dx10 ? 148 : 128;
    if ((!bc1 && !bc3 && !rgba8 && !bgra8) || header.width <= 0 || header.height <= 0) {
        if (!key.empty() && cache.size() < 4096) cache.emplace(key, stats);
        return stats;
    }
    std::ifstream in(native_file_path(utf8_path(path)), std::ios::binary);
    if (!in) return stats;
    in.seekg(0, std::ios::end);
    const std::streamoff file_size = in.tellg();
    if (file_size <= payload_offset) return stats;
    in.seekg(payload_offset, std::ios::beg);
    double red_total = 0.0;
    double green_total = 0.0;
    double blue_total = 0.0;
    long long blue_high = 0;
    long long texels = 0;
    if (rgba8 || bgra8) {
        const size_t pixel_count = static_cast<size_t>(header.width) * static_cast<size_t>(header.height);
        const size_t mip0_bytes = std::min(pixel_count * 4u, static_cast<size_t>(file_size - payload_offset));
        std::vector<unsigned char> mip0(mip0_bytes, 0);
        in.read(reinterpret_cast<char*>(mip0.data()), static_cast<std::streamsize>(mip0_bytes));
        const size_t available_pixels = static_cast<size_t>(std::max<std::streamsize>(0, in.gcount())) / 4u;
        if (available_pixels == 0) return stats;
        constexpr size_t kMaximumPixels = 262144;
        const size_t stride = std::max<size_t>(1, available_pixels / kMaximumPixels);
        for (size_t index = 0; index < available_pixels; index += stride) {
            const unsigned char* px = mip0.data() + index * 4u;
            const int r = bgra8 ? px[2] : px[0];
            const int g = px[1];
            const int b = bgra8 ? px[0] : px[2];
            red_total += r;
            green_total += g;
            blue_total += b;
            if (b > 127) ++blue_high;
            ++texels;
        }
    } else {
        const size_t block_stride = bc3 ? 16u : 8u;
        const size_t colour_offset = bc3 ? 8u : 0u;
        const size_t blocks_wide = static_cast<size_t>((header.width + 3) / 4);
        const size_t blocks_high = static_cast<size_t>((header.height + 3) / 4);
        const size_t block_count = blocks_wide * blocks_high;
        if (block_count == 0) return stats;
        // Read no more than the file holds: a header can claim any size.
        const size_t mip0_bytes = std::min(block_count * block_stride, static_cast<size_t>(file_size - payload_offset));
        std::vector<unsigned char> mip0(mip0_bytes, 0);
        in.read(reinterpret_cast<char*>(mip0.data()), static_cast<std::streamsize>(mip0_bytes));
        const size_t available_blocks = static_cast<size_t>(std::max<std::streamsize>(0, in.gcount())) / block_stride;
        if (available_blocks == 0) return stats;
        // Cap the sampled blocks so a 2048x2048 map costs the same as a small one.
        constexpr size_t kMaximumBlocks = 16384;
        const size_t stride = std::max<size_t>(1, available_blocks / kMaximumBlocks);
        for (size_t index = 0; index < available_blocks; index += stride) {
            accumulate_bc1_colour_block(
                mip0.data() + index * block_stride + colour_offset, red_total, green_total, blue_total, blue_high, texels);
        }
    }
    if (texels > 0) {
        stats.valid = true;
        stats.mean_red = static_cast<float>(red_total / static_cast<double>(texels) / 255.0);
        stats.mean_green = static_cast<float>(green_total / static_cast<double>(texels) / 255.0);
        stats.mean_blue = static_cast<float>(blue_total / static_cast<double>(texels) / 255.0);
        stats.blue_coverage = static_cast<float>(
            static_cast<double>(blue_high) / static_cast<double>(texels));
    }
    if (!key.empty() && cache.size() < 4096) cache.emplace(key, stats);
    return stats;
}

static bool dds_format_is_data_only_for_visible_base(const std::string& raw_format) {
    const std::string format = lower_copy(raw_format);
    if (format.empty()) return false;
    if (format == "bc4u" || format == "bc4s" || format == "ati1") return true;
    if (format == "bc5u" || format == "bc5s" || format == "ati2" || format == "rxgb") return true;
    if (format == "dxgi_80" || format == "dxgi_81" || format == "dxgi_83" || format == "dxgi_84") return true;
    if (format.find("bc4") != std::string::npos || format.find("bc5") != std::string::npos) return true;
    return false;
}

static int material_match_score(const TextureBinding& binding, const NativeSubmesh& mesh, const std::string& desired_role) {
    int score = 0;
    if (binding.role == desired_role) score += 100;
    if (desired_role == "material" && (binding.role == "detail" || binding.role == "specular")) score += 16;
    if (desired_role == "base" && role_is_technical_for_base(binding.role)) score -= 200;
    if (desired_role == "base" && dds_format_is_data_only_for_visible_base(binding.dds_format)) score -= 240;
    if (desired_role == "base") {
        const int largest_dimension = std::max(binding.dds_width, binding.dds_height);
        if (largest_dimension >= 2048) score += 24;
        else if (largest_dimension >= 1024) score += 18;
        else if (largest_dimension >= 512) score += 8;
        else if (largest_dimension > 0) score -= 42;
    }
    const std::string material = lower_copy(mesh.material + " " + mesh.name);
    const std::string texture = lower_copy(
        binding.texture_name + " " +
        binding.archive_path + " " +
        binding.material_name + " " +
        binding.parameter_name
    );
    std::vector<std::string> material_tokens;
    std::string current;
    for (char ch : material) {
        if (std::isalnum(static_cast<unsigned char>(ch))) current.push_back(ch);
        else if (!current.empty()) {
            material_tokens.push_back(current);
            current.clear();
        }
    }
    if (!current.empty()) material_tokens.push_back(current);
    for (const std::string& token : material_tokens) {
        if (token.size() >= 3 && texture.find(token) != std::string::npos) score += 12;
    }
    const std::string binding_material = lower_copy(binding.material_name);
    if (!binding_material.empty() && material.find(binding_material) != std::string::npos) score += 70;
    if (!binding_material.empty() && texture.find(material) != std::string::npos) score += 20;
    if (texture.find(material) != std::string::npos && !material.empty()) score += 40;
    return score;
}

static std::string normalized_material_key(const std::string& text) {
    std::string key = lower_copy(basename_from_path(text));
    if (key.ends_with(".dds")) key = key.substr(0, key.size() - 4);
    return key;
}

static std::string normalized_texture_family_key(const std::string& text) {
    std::string key = normalized_material_key(text);
    for (const std::string& suffix : {"_disp", "_ma", "_mg", "_sp", "_m", "_n", "_o", "_dr"}) {
        if (key.size() > suffix.size() && key.ends_with(suffix)) {
            key.resize(key.size() - suffix.size());
            break;
        }
    }
    return key;
}

static bool material_keys_overlap(const std::string& a, const std::string& b) {
    if (a.empty() || b.empty()) return false;
    return a == b || a.find(b) != std::string::npos || b.find(a) != std::string::npos;
}

static std::vector<std::string> material_key_tokens(const std::string& key) {
    std::vector<std::string> tokens;
    std::string current;
    for (char ch : lower_copy(key)) {
        if (std::isalnum(static_cast<unsigned char>(ch))) current.push_back(ch);
        else if (!current.empty()) {
            tokens.push_back(current);
            current.clear();
        }
    }
    if (!current.empty()) tokens.push_back(current);
    return tokens;
}

static bool material_key_has_token(const std::string& key, const std::string& token) {
    const std::vector<std::string> tokens = material_key_tokens(key);
    return std::find(tokens.begin(), tokens.end(), token) != tokens.end();
}

static std::vector<std::string> material_identity_tokens(const std::string& key) {
    std::vector<std::string> result;
    for (const std::string& token : material_key_tokens(key)) {
        if (token == "cd" || token == "00" || token == "01" || token == "02" || token == "03") continue;
        if (token.size() < 3) continue;
        result.push_back(token);
    }
    return result;
}

static int material_key_token_cover_score(const std::string& texture_family_key, const std::string& mesh_key) {
    const std::vector<std::string> mesh_tokens = material_identity_tokens(mesh_key);
    if (texture_family_key.empty() || mesh_tokens.empty()) return 0;
    int matched = 0;
    for (const std::string& token : mesh_tokens) {
        if (material_key_has_token(texture_family_key, token)) ++matched;
    }
    if (matched == static_cast<int>(mesh_tokens.size())) {
        return 118 + matched * 12;
    }
    if (matched >= 2) {
        return matched * 34;
    }
    return 0;
}

static const std::vector<std::string>& material_identity_specific_part_tokens() {
    static const std::vector<std::string> tokens = {
        "hand", "head", "foot", "eye", "eyecover", "hair", "beard", "fur", "arm", "leg", "lb", "ub",
        "uw", "underwear", "nude",
        "hel", "helmet", "mask", "chain", "blade", "guard", "handle", "acc", "belt", "cloak", "flag", "cloth", "fabric", "sho"
    };
    return tokens;
}

static bool material_identity_has_conflicting_specific_part(
    const std::string& texture_family_key,
    const std::string& mesh_key_a,
    const std::string& mesh_key_b
) {
    if (texture_family_key.empty()) return false;
    for (const std::string& token : material_identity_specific_part_tokens()) {
        if (!material_key_has_token(texture_family_key, token)) continue;
        if (material_key_has_token(mesh_key_a, token) || material_key_has_token(mesh_key_b, token)) continue;
        return true;
    }
    return false;
}

static int material_identity_extra_part_penalty(const std::string& texture_family_key, const std::string& mesh_key_a, const std::string& mesh_key_b) {
    if (texture_family_key.empty()) return 0;
    int penalty = 0;
    for (const std::string& token : material_identity_specific_part_tokens()) {
        if (!material_key_has_token(texture_family_key, token)) continue;
        if (material_key_has_token(mesh_key_a, token) || material_key_has_token(mesh_key_b, token)) continue;
        penalty += 96;
    }
    return penalty;
}

static bool model_family_fallback_allowed_for_sidecar_ref(
    const std::string& ref_material_key,
    const std::string& texture_family_key,
    const std::string& model_family_key
) {
    if (ref_material_key.empty() || model_family_key.empty()) return false;
    if (!material_keys_overlap(ref_material_key, model_family_key)) return false;
    if (ref_material_key == model_family_key) return true;
    if (material_identity_has_conflicting_specific_part(ref_material_key, model_family_key, "")) return false;
    if (material_identity_has_conflicting_specific_part(texture_family_key, model_family_key, "")) return false;
    return material_identity_extra_part_penalty(ref_material_key, model_family_key, "") == 0
        && material_identity_extra_part_penalty(texture_family_key, model_family_key, "") == 0;
}

static bool material_keys_match_for_identity(const std::string& candidate_key, const std::string& mesh_key) {
    if (material_keys_overlap(candidate_key, mesh_key)) return true;
    const int cover_score = material_key_token_cover_score(candidate_key, mesh_key)
        - material_identity_extra_part_penalty(candidate_key, mesh_key, "");
    return cover_score >= 100;
}

// Wrapper order says which of a model's materials a submesh uses. It is not a
// claim that a material's own maps belong to one submesh only: a model can bind
// the same material to several submeshes, and only the one whose local index
// happened to equal the wrapper index kept its textures.
//
// Sharing a material name is not enough on its own to make two wrappers'
// textures interchangeable. On cd_m0041_00_woodenowl_00_0001 the Eye and Body
// submeshes both declare CD_M0041_00_WoodenOwl_0001 yet bind blackoil and the
// owl's own atlas respectively, so the Eye's texture must not reach the Body.
// The candidate also has to *be* the mesh's material, which is what makes
// cd_phm_02_acc_0032 shared by two sword accessory submeshes safe to reuse.
static bool binding_texture_family_is_mesh_material(
    const TextureBinding& binding,
    const NativeSubmesh& mesh
) {
    const std::string mesh_key = normalized_material_key(mesh.material);
    if (mesh_key.empty()) return false;
    const std::string binding_key = normalized_material_key(binding.material_name);
    if (binding_key.empty() || !material_keys_match_for_identity(binding_key, mesh_key)) return false;
    const std::string texture_family_key = normalized_texture_family_key(
        binding.texture_name.empty() ? binding.archive_path : binding.texture_name);
    return material_keys_match_for_identity(texture_family_key, mesh_key);
}

static std::string material_component_key_from_path(const std::string& path) {
    std::string key = normalized_material_key(stem_from_path(path));
    bool stripped = true;
    while (stripped) {
        stripped = false;
        for (const std::string& suffix : {"_sub01", "_sub02", "_sub03", "_sub1", "_sub2", "_sub3", "_dm01", "_dm02", "_dm", "_op", "_v", "_s"}) {
            if (key.size() > suffix.size() && key.ends_with(suffix)) {
                key.resize(key.size() - suffix.size());
                stripped = true;
                break;
            }
        }
    }
    return key;
}

static std::string material_component_scope_id_for_mesh(const NativeSubmesh& mesh) {
    return lower_copy(native_archive_path(mesh.source_model_path))
        + "#model_property=" + std::to_string(mesh.model_property_index);
}

static bool material_sidecar_matches_mesh_source(const TextureBinding& binding, const NativeSubmesh& mesh) {
    if (binding.sidecar_path.empty() || mesh.source_model_path.empty()) return true;
    const std::string sidecar_key = material_component_key_from_path(binding.sidecar_path);
    const std::string mesh_source_key = material_component_key_from_path(mesh.source_model_path);
    if (sidecar_key.empty() || mesh_source_key.empty()) return true;
    return sidecar_key == mesh_source_key || material_keys_overlap(sidecar_key, mesh_source_key);
}

static bool material_binding_matches_mesh_source(const TextureBinding& binding, const NativeSubmesh& mesh) {
    const std::string binding_component_scope = lower_copy(binding.component_scope_id);
    if (!binding_component_scope.empty()
        && !binding_component_scope.starts_with("sidecar:")
        && binding_component_scope != material_component_scope_id_for_mesh(mesh)) {
        return false;
    }
    const bool exact_shared_material = binding_texture_family_is_mesh_material(binding, mesh);
    if (!material_sidecar_matches_mesh_source(binding, mesh) && !exact_shared_material) return false;
    if (binding.source_authority != "embedded_mesh" || binding.linked_mesh_path.empty() || mesh.source_model_path.empty()) {
        return true;
    }
    const std::string binding_key = material_component_key_from_path(binding.linked_mesh_path);
    const std::string mesh_source_key = material_component_key_from_path(mesh.source_model_path);
    if (binding_key.empty() || mesh_source_key.empty()) return true;
    return binding_key == mesh_source_key || material_keys_overlap(binding_key, mesh_source_key) || exact_shared_material;
}

static int material_identity_text_match_score(const TextureBinding& binding, const NativeSubmesh& mesh) {
    const std::string mesh_text = lower_copy(mesh.material + " " + mesh.name);
    const std::string binding_text = lower_copy(binding.material_name + " " + binding.texture_name + " " + binding.archive_path);
    const std::string mesh_key_a = normalized_material_key(mesh.material);
    const std::string mesh_key_b = normalized_material_key(mesh.name);
    const std::string binding_key = normalized_material_key(binding.material_name);
    const std::string texture_family_key = normalized_texture_family_key(binding.texture_name.empty() ? binding.archive_path : binding.texture_name);
    int score = 0;
    if (!binding_key.empty() && (!mesh_key_a.empty() || !mesh_key_b.empty())) {
        if (binding_key == mesh_key_a || binding_key == mesh_key_b) score += 160;
        if (material_keys_overlap(binding_key, mesh_key_a)) score += 72;
        if (material_keys_overlap(binding_key, mesh_key_b)) score += 72;
        if (material_keys_overlap(texture_family_key, mesh_key_a)) score += 132;
        if (material_keys_overlap(texture_family_key, mesh_key_b)) score += 132;
        if (score == 0) {
            const int token_bridge_score =
                material_key_token_cover_score(binding_key, mesh_key_a)
                + material_key_token_cover_score(binding_key, mesh_key_b)
                + material_key_token_cover_score(texture_family_key, mesh_key_a)
                + material_key_token_cover_score(texture_family_key, mesh_key_b);
            if (token_bridge_score < 100) return 0;
            score += token_bridge_score;
        }
    }
    if (!texture_family_key.empty()) {
        if (material_keys_overlap(texture_family_key, mesh_key_a)) score += 80;
        if (material_keys_overlap(texture_family_key, mesh_key_b)) score += 80;
        score += material_key_token_cover_score(texture_family_key, mesh_key_a);
        score += material_key_token_cover_score(texture_family_key, mesh_key_b);
    }
    std::string current;
    std::vector<std::string> mesh_tokens;
    for (char ch : mesh_text) {
        if (std::isalnum(static_cast<unsigned char>(ch))) current.push_back(ch);
        else if (!current.empty()) {
            mesh_tokens.push_back(current);
            current.clear();
        }
    }
    if (!current.empty()) mesh_tokens.push_back(current);
    for (const std::string& token : mesh_tokens) {
        if (token.size() >= 4 && binding_text.find(token) != std::string::npos) score += 14;
    }
    score -= material_identity_extra_part_penalty(texture_family_key, mesh_key_a, mesh_key_b);
    return score;
}

static int material_identity_match_score(const TextureBinding& binding, const NativeSubmesh& mesh) {
    const int text_score = material_identity_text_match_score(binding, mesh);
    if (binding.material_wrapper_order_authoritative && binding.material_wrapper_index >= 0 && mesh.source_local_submesh_index >= 0) {
        if (!material_binding_matches_mesh_source(binding, mesh)) return 0;
        if (binding.material_wrapper_index == mesh.source_local_submesh_index) {
            return 220 + std::min(std::max(text_score, 0), 180);
        }
        const std::string mesh_submesh_key = normalized_material_key(mesh.name);
        const std::string mesh_material_key = normalized_material_key(mesh.material);
        const std::string binding_key = normalized_material_key(binding.material_name);
        const std::string texture_family_key = normalized_texture_family_key(binding.texture_name.empty() ? binding.archive_path : binding.texture_name);
        const bool texture_family_matches_mesh_material = binding_texture_family_is_mesh_material(binding, mesh);
        const bool conflicting_specific_part =
            material_identity_has_conflicting_specific_part(binding_key, mesh_material_key, mesh_submesh_key)
            || material_identity_has_conflicting_specific_part(texture_family_key, mesh_material_key, mesh_submesh_key);
        if (conflicting_specific_part && !texture_family_matches_mesh_material) {
            return 0;
        }
        // A shared material is not a cross-wrapper leak. Without this a second
        // submesh bound to the same material scored zero identity and lost its
        // albedo, because its own name never overlaps the material's name.
        const bool submesh_specific_match =
            material_keys_overlap(binding_key, mesh_submesh_key)
            || material_keys_overlap(texture_family_key, mesh_submesh_key)
            || texture_family_matches_mesh_material;
        return submesh_specific_match && text_score >= 120 ? std::min(text_score, 220) : 0;
    }
    return text_score;
}

static bool material_wrapper_matches_mesh_local_index(const TextureBinding& binding, const NativeSubmesh& mesh) {
    return binding.material_wrapper_order_authoritative
        && binding.material_wrapper_index >= 0
        && mesh.source_local_submesh_index >= 0
        && binding.material_wrapper_index == mesh.source_local_submesh_index
        && material_binding_matches_mesh_source(binding, mesh);
}

static bool material_identity_requires_exact_path_match(const TextureBinding& binding, const NativeSubmesh& mesh) {
    const std::string binding_material = lower_copy(binding.material_name);
    const std::string mesh_material = lower_copy(mesh.material + " " + mesh.name);
    return binding_material.find(".dds") != std::string::npos && mesh_material.find(".dds") != std::string::npos;
}

static bool authoritative_wrapper_visible_base_for_mesh(const TextureBinding& binding, const NativeSubmesh& mesh) {
    if (binding.role != "base") return false;
    if (binding.source_authority != "exact_sidecar") return false;
    if (!binding.material_wrapper_order_authoritative) return false;
    if (!parameter_is_authoritative_visible_base(binding.parameter_name)) return false;
    if (technical_for_visible_base(binding.parameter_name, binding.archive_path, binding.role)) return false;
    if (placeholder_visible_base_path(binding.archive_path) || placeholder_visible_base_path(binding.texture_name)) return false;
    if (base_binding_is_low_authority_overlay(&binding)) return false;
    return material_wrapper_matches_mesh_local_index(binding, mesh) || material_identity_match_score(binding, mesh) >= 300;
}

static bool support_role_requires_material_scope(const std::string& desired_role) {
    return desired_role == "normal"
        || desired_role == "material"
        || desired_role == "height"
        || desired_role == "specular"
        || desired_role == "detail"
        || desired_role == "emissive";
}

static int support_role_identity_threshold(const std::string& desired_role) {
    if (desired_role == "height") return 120;
    if (desired_role == "normal") return 96;
    if (desired_role == "material" || desired_role == "specular") return 88;
    if (desired_role == "detail") return 72;
    if (desired_role == "emissive") return 72;
    return 0;
}

static bool texture_family_clearly_matches_mesh(const std::string& texture_family_key, const NativeSubmesh& mesh) {
    if (texture_family_key.empty()) return false;
    const std::string mesh_material_key = normalized_material_key(mesh.material);
    const std::string mesh_name_key = normalized_material_key(mesh.name);
    return material_keys_match_for_identity(texture_family_key, mesh_material_key)
        || material_keys_match_for_identity(texture_family_key, mesh_name_key);
}

static bool native_base_text_has_any(const std::string& text, std::initializer_list<const char*> tokens) {
    for (const char* token : tokens) {
        if (text.find(token) != std::string::npos) return true;
    }
    return false;
}

static bool parameter_is_generic_color_texture_layer(const std::string& parameter_name) {
    const std::string key = normalized_key(parameter_name);
    if (key.find("colortexture") == std::string::npos) return false;
    if (
        key == "basecolortexture"
        || key == "diffusetexture"
        || key == "albedotexture"
        || key == "overlaycolortexture"
        || key.find("basecolor") != std::string::npos
        || key.find("diffuse") != std::string::npos
        || key.find("albedo") != std::string::npos
    ) {
        return false;
    }
    return true;
}

static bool base_binding_is_layer_albedo_candidate(const TextureBinding& binding) {
    const std::string role = lower_copy(binding.layer_role);
    const std::string parameter = normalized_key(binding.parameter_name);
    const std::string path_text = lower_copy(binding.archive_path + " " + binding.texture_name);
    if (role == "detail" || role == "grime" || role == "damage" || role == "layer") return true;
    if (binding.visible_class == "layer_visible") return true;
    if (parameter_is_generic_color_texture_layer(binding.parameter_name)) return true;
    if (native_base_text_has_any(parameter, {"grime", "detail", "damage", "dye", "layer", "blend", "decal"})) return true;
    if (path_text.find("texturelayer") != std::string::npos) return true;
    return false;
}

static bool base_binding_looks_like_layer_or_environment_albedo(const TextureBinding& binding) {
    const std::string text = lower_copy(
        binding.archive_path + " " + binding.texture_name + " " + binding.parameter_name + " " +
        binding.layer_role + " " + binding.visible_class
    );
    return native_base_text_has_any(text, {
        "texturelayer",
        "grime",
        "damage",
        "damaged",
        "scar",
        "wound",
        "blood",
        "detail",
        "floor",
        "soil",
        "ground",
        "terrain",
        "stone",
        "rock",
        "dirt",
        "mud",
        "sand",
        "grass",
        "akapen"
    });
}

static bool base_binding_texture_family_matches_mesh(const TextureBinding& binding, const NativeSubmesh& mesh) {
    const std::string texture_family_key = normalized_texture_family_key(
        binding.texture_name.empty() ? binding.archive_path : binding.texture_name
    );
    return texture_family_clearly_matches_mesh(texture_family_key, mesh);
}

static bool base_binding_is_wrong_family_layer_or_environment(const TextureBinding& binding, const NativeSubmesh& mesh) {
    return base_binding_looks_like_layer_or_environment_albedo(binding)
        && !base_binding_texture_family_matches_mesh(binding, mesh);
}

static bool evidence_token_boundary(char ch) {
    return !std::isalnum(static_cast<unsigned char>(ch));
}

static bool evidence_contains_token(const std::string& evidence, const std::string& token) {
    if (token.empty()) return false;
    size_t pos = 0;
    while ((pos = evidence.find(token, pos)) != std::string::npos) {
        const bool left_boundary = pos == 0 || evidence_token_boundary(evidence[pos - 1]);
        const size_t end = pos + token.size();
        const bool right_boundary = end >= evidence.size() || evidence_token_boundary(evidence[end]);
        if (left_boundary && right_boundary) return true;
        pos = end;
    }
    return false;
}

static bool mesh_looks_like_skin_surface(const NativeSubmesh& mesh) {
    const std::string text = lower_copy(mesh.material + " " + mesh.name + " " + mesh.source_component_label);
    for (const char* token : {
        "nude",
        "skin",
        "body",
        "head",
        "hand",
        "face",
        "arm",
        "leg",
        "foot"
    }) {
        if (evidence_contains_token(text, token)) return true;
    }
    return false;
}

static bool selected_base_is_semantically_unsafe_skin_albedo(const TextureBinding& binding, const NativeSubmesh& mesh) {
    return mesh_looks_like_skin_surface(mesh)
        && base_binding_is_wrong_family_layer_or_environment(binding, mesh);
}

static bool base_binding_has_unsafe_cross_part_texture_family(const TextureBinding& binding, const NativeSubmesh& mesh) {
    if (material_wrapper_matches_mesh_local_index(binding, mesh)) return false;
    const std::string texture_family_key = normalized_texture_family_key(binding.texture_name.empty() ? binding.archive_path : binding.texture_name);
    if (!material_identity_has_conflicting_specific_part(
        texture_family_key,
        normalized_material_key(mesh.material),
        normalized_material_key(mesh.name))) {
        return false;
    }
    return !texture_family_clearly_matches_mesh(texture_family_key, mesh);
}

static bool binding_is_overlay_base_fallback_candidate(const TextureBinding& binding, const NativeSubmesh& mesh) {
    if (binding.source_path.empty() || binding.role != "base") return false;
    if (placeholder_visible_base_path(binding.archive_path) || placeholder_visible_base_path(binding.texture_name)) return false;
    if (technical_for_visible_base(binding.parameter_name, binding.archive_path, binding.role)) return false;
    if (dds_format_is_data_only_for_visible_base(binding.dds_format)) return false;
    const std::string parameter_key = normalized_key(binding.parameter_name);
    const bool overlay_hint =
        parameter_key.find("overlaycolor") != std::string::npos
        || low_authority_base_path(binding.archive_path)
        || low_authority_base_path(binding.texture_name);
    if (!overlay_hint) return false;
    if (!material_binding_matches_mesh_source(binding, mesh)) return false;
    const int identity_score = material_identity_match_score(binding, mesh);
    if (!material_wrapper_matches_mesh_local_index(binding, mesh) && identity_score < 300) return false;
    if (base_binding_has_unsafe_cross_part_texture_family(binding, mesh)) return false;
    return true;
}

static bool binding_is_authoritative_same_family_overlay_base(const TextureBinding& binding, const NativeSubmesh& mesh) {
    if (!binding_is_overlay_base_fallback_candidate(binding, mesh)) return false;
    if (binding.source_authority != "exact_sidecar") return false;
    if (normalized_key(binding.parameter_name).find("overlaycolor") == std::string::npos) return false;
    return base_binding_texture_family_matches_mesh(binding, mesh);
}

static bool mesh_has_apparel_slot_surface_for_base_selection(const NativeSubmesh& mesh) {
    std::string evidence = lower_copy(mesh.material + " " + mesh.name + " " + mesh.source_component_label + " " + mesh.source_model_path);
    std::replace(evidence.begin(), evidence.end(), '\\', '/');
    return evidence.find("/9_upperbody/") != std::string::npos
        || evidence.find("/10_lowerbody/") != std::string::npos
        || evidence.find("_ub_") != std::string::npos
        || evidence.find("_lb_") != std::string::npos
        || evidence.find("upperbody") != std::string::npos
        || evidence.find("lowerbody") != std::string::npos
        || evidence.find("pants") != std::string::npos
        || evidence.find("trouser") != std::string::npos
        || evidence.find("skirt") != std::string::npos
        || evidence.find("dress") != std::string::npos
        || evidence.find("tunic") != std::string::npos
        || evidence.find("sleeve") != std::string::npos;
}

static bool binding_is_primary_apparel_base_color(const TextureBinding& binding) {
    const std::string parameter = normalized_key(binding.parameter_name);
    if (base_binding_is_low_authority_overlay(&binding)) return false;
    return binding.visible_class == "primary_visible"
        || parameter.find("basecolor") != std::string::npos
        || parameter.find("diffusetexture") != std::string::npos
        || parameter.find("albedotexture") != std::string::npos;
}

static bool selected_base_should_yield_to_overlay(
    const TextureBinding* selected,
    const TextureBinding& overlay,
    const NativeSubmesh& mesh,
    int selected_score,
    int overlay_score
) {
    if (selected == nullptr) return true;
    if (!binding_is_authoritative_same_family_overlay_base(overlay, mesh)) return false;
    // Same reasoning as the overlay score in the selector: if what is already
    // selected is the part's own primary base colour, an overlay has nothing to
    // stand in for. The apparel-slot test that used to gate this only knew
    // about torsos and legs, so gloves, hoods and boots still yielded.
    if (binding_is_primary_apparel_base_color(*selected)) {
        return false;
    }
    const bool selected_wrong_layer = base_binding_is_wrong_family_layer_or_environment(*selected, mesh);
    const bool selected_texture_layer = lower_copy(selected->archive_path + " " + selected->texture_name).find("texturelayer") != std::string::npos;
    return selected_wrong_layer || (selected_texture_layer && overlay_score >= selected_score - 180);
}

static const TextureBinding* best_overlay_base_fallback(
    const std::vector<TextureBinding>& bindings,
    const NativeSubmesh& mesh,
    int* selected_score = nullptr
) {
    const TextureBinding* best = nullptr;
    int best_score = -100000;
    for (const TextureBinding& binding : bindings) {
        if (!binding_is_overlay_base_fallback_candidate(binding, mesh)) continue;
        const int identity_score = material_identity_match_score(binding, mesh);
        int score = material_match_score(binding, mesh, "base") + identity_score / 2;
        score += visible_class_priority(binding.visible_class) * 18;
        if (material_wrapper_matches_mesh_local_index(binding, mesh)) score += 280;
        if (binding.source_authority == "exact_sidecar") score += 160;
        if (binding.source_authority == "embedded_mesh") score += 120;
        if (normalized_key(binding.parameter_name).find("overlaycolor") != std::string::npos) score += 80;
        if (base_binding_texture_family_matches_mesh(binding, mesh)) score += 90;
        const int largest_dimension = std::max(binding.dds_width, binding.dds_height);
        if (largest_dimension >= 1024) score += 42;
        else if (largest_dimension >= 512) score += 20;
        if (score > best_score) {
            best_score = score;
            best = &binding;
        }
    }
    if (selected_score != nullptr) *selected_score = best == nullptr ? 0 : best_score;
    return best;
}

static void append_rejected_binding_example(
    std::vector<std::string>* rejected_examples,
    const std::string& desired_role,
    const std::string& reason,
    const TextureBinding& binding,
    const NativeSubmesh& mesh,
    int identity_score = -1
) {
    if (rejected_examples == nullptr || rejected_examples->size() >= 16) return;
    std::string text =
        desired_role + " rejected " + reason + " candidate "
        + (binding.texture_name.empty() ? basename_from_path(binding.archive_path) : binding.texture_name)
        + " for " + mesh.material;
    if (identity_score >= 0) {
        text += " identity=" + std::to_string(identity_score);
    }
    rejected_examples->push_back(text);
}
