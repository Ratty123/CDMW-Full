#include "texture_tool_internal.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cctype>
#include <cstring>
#include <exception>
#include <filesystem>
#include <iostream>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include "../../common/native_diagnostics.h"

namespace fs = std::filesystem;

namespace {

std::string lower_copy(std::string value) {
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char ch) {
        return static_cast<char>(std::tolower(ch));
    });
    return value;
}

std::string encode_error(const EncodeJob& job, const std::string& message) {
    return "{\"status\":\"error\",\"backend\":\"directxtex_native_0.2\",\"source_path\":\"" +
        json_escape(wide_to_utf8(job.input)) + "\",\"output_path\":\"" +
        json_escape(wide_to_utf8(job.output)) + "\",\"message\":\"" + json_escape(message) + "\"}";
}

std::string hresult_message(const char* operation, HRESULT hr) {
    std::ostringstream out;
    out << operation << " failed: 0x" << std::hex << static_cast<unsigned int>(hr);
    return out.str();
}

DirectX::TEX_FILTER_FLAGS mip_filter_flags(const EncodeJob& job) {
    unsigned int flags = static_cast<unsigned int>(DirectX::TEX_FILTER_DEFAULT);
    const std::string policy = lower_copy(job.mip_alpha_policy);
    if (policy == "separate" || policy == "preserve_coverage") {
        flags |= static_cast<unsigned int>(DirectX::TEX_FILTER_SEPARATE_ALPHA);
    }
    return static_cast<DirectX::TEX_FILTER_FLAGS>(flags);
}

DirectX::TEX_ALPHA_MODE alpha_mode_from_name(const std::string& raw_mode) {
    const std::string mode = lower_copy(raw_mode);
    if (mode == "straight") return DirectX::TEX_ALPHA_MODE_STRAIGHT;
    if (mode == "premultiplied") return DirectX::TEX_ALPHA_MODE_PREMULTIPLIED;
    if (mode == "opaque") return DirectX::TEX_ALPHA_MODE_OPAQUE;
    if (mode == "custom") return DirectX::TEX_ALPHA_MODE_CUSTOM;
    return DirectX::TEX_ALPHA_MODE_UNKNOWN;
}

bool is_16bit_unorm_format(DXGI_FORMAT format) {
    return format == DXGI_FORMAT_R16_UNORM ||
        format == DXGI_FORMAT_R16G16_UNORM ||
        format == DXGI_FORMAT_R16G16B16A16_UNORM;
}

DXGI_FORMAT intermediate_format_for_target(DXGI_FORMAT target_format, DXGI_FORMAT source_format) {
    switch (target_format) {
    case DXGI_FORMAT_BC6H_UF16:
    case DXGI_FORMAT_BC6H_SF16:
        return DXGI_FORMAT_R16G16B16A16_FLOAT;
    case DXGI_FORMAT_BC4_SNORM:
    case DXGI_FORMAT_BC5_SNORM:
        return DXGI_FORMAT_R16G16B16A16_FLOAT;
    case DXGI_FORMAT_BC4_UNORM:
    case DXGI_FORMAT_BC5_UNORM:
        if (is_16bit_unorm_format(source_format)) {
            return DXGI_FORMAT_R16G16B16A16_UNORM;
        }
        return DXGI_FORMAT_R8G8B8A8_UNORM;
    default:
        if (DirectX::IsCompressed(target_format)) {
            return is_srgb_format(target_format)
                ? DXGI_FORMAT_R8G8B8A8_UNORM_SRGB
                : DXGI_FORMAT_R8G8B8A8_UNORM;
        }
        return target_format;
    }
}

void renormalize_normal_mips(DirectX::ScratchImage& image) {
    const DirectX::TexMetadata& meta = image.GetMetadata();
    if (meta.mipLevels <= 1 || meta.format != DXGI_FORMAT_R8G8B8A8_UNORM) {
        return;
    }
    for (size_t item = 0; item < meta.arraySize; ++item) {
        for (size_t mip = 1; mip < meta.mipLevels; ++mip) {
            const DirectX::Image* level = image.GetImage(mip, item, 0);
            if (!level || !level->pixels) continue;
            for (size_t y = 0; y < level->height; ++y) {
                uint8_t* row = level->pixels + y * level->rowPitch;
                for (size_t x = 0; x < level->width; ++x) {
                    uint8_t* px = row + x * 4;
                    float nx = (static_cast<float>(px[0]) / 127.5f) - 1.0f;
                    float ny = (static_cast<float>(px[1]) / 127.5f) - 1.0f;
                    float nz = (px[2] == 0)
                        ? std::sqrt(std::max(0.0f, 1.0f - (nx * nx + ny * ny)))
                        : ((static_cast<float>(px[2]) / 127.5f) - 1.0f);
                    const float len = std::sqrt(nx * nx + ny * ny + nz * nz);
                    if (len > 1e-6f) {
                        nx /= len;
                        ny /= len;
                        nz /= len;
                        px[0] = static_cast<uint8_t>(std::clamp(std::lround((nx * 0.5f + 0.5f) * 255.0f), 0L, 255L));
                        px[1] = static_cast<uint8_t>(std::clamp(std::lround((ny * 0.5f + 0.5f) * 255.0f), 0L, 255L));
                        if (px[2] != 0) {
                            px[2] = static_cast<uint8_t>(std::clamp(std::lround((nz * 0.5f + 0.5f) * 255.0f), 0L, 255L));
                        }
                    }
                }
            }
        }
    }
}

size_t maximum_mip_count(size_t width, size_t height) {
    size_t levels = 1;
    while (width > 1 || height > 1) {
        width = std::max<size_t>(1, width / 2);
        height = std::max<size_t>(1, height / 2);
        ++levels;
    }
    return levels;
}

using RgbaBlock = std::array<uint8_t, 64>;

struct RgbaBlockHash {
    size_t operator()(const RgbaBlock& block) const noexcept {
        return std::hash<std::string_view>{}(
            std::string_view(reinterpret_cast<const char*>(block.data()), block.size()));
    }
};

RgbaBlock rgba_block(const DirectX::Image& image, size_t index) {
    const size_t columns = (image.width + 3) / 4;
    const size_t x = (index % columns) * 4;
    const size_t y = (index / columns) * 4;
    const size_t width = std::min<size_t>(4, image.width - x);
    const size_t height = std::min<size_t>(4, image.height - y);
    RgbaBlock block;
    // Match DirectXTex's partial-block replication, including 1/2/3-pixel mips.
    constexpr size_t replicate[] = {0, 0, 0, 1};
    for (size_t row = 0; row < height; ++row) {
        const uint8_t* source = image.pixels + (y + row) * image.rowPitch + x * 4;
        std::memcpy(block.data() + row * 16, source, width * 4);
        for (size_t column = width; column < 4; ++column) {
            std::memcpy(block.data() + row * 16 + column * 4, block.data() + row * 16 + replicate[column] * 4, 4);
        }
    }
    for (size_t row = height; row < 4; ++row) {
        std::memcpy(block.data() + row * 16, block.data() + replicate[row] * 16, 16);
    }
    return block;
}

}  // namespace

HRESULT compress_bc7_repeated_blocks(
    const DirectX::ScratchImage& source, DXGI_FORMAT format, DirectX::ScratchImage& output,
    DirectX::TEX_COMPRESS_FLAGS extra_flags) {
    const auto compress_flags = static_cast<DirectX::TEX_COMPRESS_FLAGS>(
        static_cast<unsigned int>(DirectX::TEX_COMPRESS_PARALLEL) | static_cast<unsigned int>(extra_flags));
    auto metadata = source.GetMetadata();
    if ((format != DXGI_FORMAT_BC7_UNORM && format != DXGI_FORMAT_BC7_UNORM_SRGB) ||
        (metadata.format != DXGI_FORMAT_R8G8B8A8_UNORM && metadata.format != DXGI_FORMAT_R8G8B8A8_UNORM_SRGB)) {
        return E_INVALIDARG;
    }
    metadata.format = format;
    HRESULT hr = output.Initialize(metadata);
    if (FAILED(hr)) return hr;
    if (source.GetImageCount() != output.GetImageCount()) return E_FAIL;

    // Bound scratch memory independently of texture size. BC7 encodes each 4x4
    // block independently: identical RGBA bytes need the same expensive search
    // only once, including repeats in later chunks/mips. Keep the original
    // compressor, flags, mip pixels and output order.
    constexpr size_t chunk_blocks = 65536;
    constexpr size_t atlas_columns = 256;
    using EncodedBlock = std::array<uint8_t, 16>;
    std::unordered_map<RgbaBlock, EncodedBlock, RgbaBlockHash> reused;
    reused.reserve(chunk_blocks);
    for (size_t image_index = 0; image_index < source.GetImageCount(); ++image_index) {
        const auto& image = source.GetImages()[image_index];
        const auto& destination = output.GetImages()[image_index];
        const size_t columns = (image.width + 3) / 4;
        const size_t block_count = columns * ((image.height + 3) / 4);
        for (size_t start = 0; start < block_count; start += chunk_blocks) {
            const size_t count = std::min(chunk_blocks, block_count - start);
            std::unordered_map<RgbaBlock, size_t, RgbaBlockHash> unique;
            unique.reserve(count);
            std::vector<std::pair<size_t, size_t>> indices;
            indices.reserve(count);
            for (size_t index = 0; index < count; ++index) {
                const size_t original = start + index;
                const auto block = rgba_block(image, original);
                const auto cached = reused.find(block);
                if (cached != reused.end()) {
                    std::memcpy(destination.pixels + (original / columns) * destination.rowPitch + (original % columns) * 16,
                                cached->second.data(), 16);
                    continue;
                }
                const auto [entry, inserted] = unique.try_emplace(block, unique.size());
                indices.emplace_back(original, entry->second);
            }
            if (unique.empty()) continue;
            const size_t packed_columns = std::min(atlas_columns, unique.size());
            const size_t packed_rows = (unique.size() + packed_columns - 1) / packed_columns;
            DirectX::ScratchImage packed;
            hr = packed.Initialize2D(image.format, packed_columns * 4, packed_rows * 4, 1, 1);
            if (FAILED(hr)) return hr;
            std::memset(packed.GetPixels(), 0, packed.GetPixelsSize());
            const auto& atlas = packed.GetImages()[0];
            for (const auto& [block, index] : unique) {
                uint8_t* target = atlas.pixels + (index / packed_columns) * 4 * atlas.rowPitch + (index % packed_columns) * 16;
                for (size_t row = 0; row < 4; ++row) {
                    std::memcpy(target + row * atlas.rowPitch, block.data() + row * 16, 16);
                }
            }
            DirectX::ScratchImage compressed;
            hr = DirectX::Compress(atlas, format, compress_flags,
                                   DirectX::TEX_THRESHOLD_DEFAULT, compressed);
            if (FAILED(hr)) return hr;
            const auto& encoded = compressed.GetImages()[0];
            for (const auto& [original, distinct] : indices) {
                std::memcpy(destination.pixels + (original / columns) * destination.rowPitch + (original % columns) * 16,
                            encoded.pixels + (distinct / packed_columns) * encoded.rowPitch + (distinct % packed_columns) * 16, 16);
            }
            // Keep at most one chunk of completed blocks. Clearing only changes
            // reuse opportunities; all misses still use the identical encoder.
            if (reused.size() + unique.size() > chunk_blocks) reused.clear();
            for (const auto& [block, distinct] : unique) {
                EncodedBlock bytes;
                std::memcpy(bytes.data(), encoded.pixels + (distinct / packed_columns) * encoded.rowPitch + (distinct % packed_columns) * 16, 16);
                reused.emplace(block, bytes);
            }
        }
    }
    return S_OK;
}

static DirectX::WIC_FLAGS source_policy_wic_flags(const std::string& source_color_policy) {
    DirectX::WIC_FLAGS wic_flags = DirectX::WIC_FLAGS_NONE;
    if (source_color_policy == "ignore_srgb_metadata" || source_color_policy == "assume_srgb") {
        // For "assume_srgb", bypass WIC's sRGB/gAMA inspection (which otherwise lets
        // gAMA=100000 override WIC_FLAGS_DEFAULT_SRGB) and override to UNORM_SRGB below.
        wic_flags = static_cast<DirectX::WIC_FLAGS>(
            static_cast<unsigned int>(wic_flags) |
            static_cast<unsigned int>(DirectX::WIC_FLAGS_IGNORE_SRGB)
        );
    }

    return wic_flags;
}

std::string encode_dds_job(const EncodeJob& job) {
    const auto started = std::chrono::steady_clock::now();
    if (!job.overwrite && fs::exists(fs::path(win32_file_path(job.output)))) {
        return encode_error(job, "output exists and overwrite=false");
    }

    const DXGI_FORMAT target_format = dxgi_format_from_name(job.format);
    if (target_format == DXGI_FORMAT_UNKNOWN) {
        return encode_error(job, "unsupported DDS format " + job.format);
    }
    const auto target_data_type = DirectX::FormatDataType(target_format);
    if (target_data_type == DirectX::FORMAT_TYPE_UINT || target_data_type == DirectX::FORMAT_TYPE_SINT) {
        return encode_error(job, "integer DDS target format " + job.format + " is not supported");
    }

    const std::string source_color_policy = lower_copy(job.source_color_policy);
    if (source_color_policy != "auto" &&
        source_color_policy != "ignore_srgb_metadata" &&
        source_color_policy != "assume_srgb") {
        return encode_error(job, "unsupported source_color_policy " + job.source_color_policy);
    }
    const std::string mip_alpha_policy = lower_copy(job.mip_alpha_policy);
    if (mip_alpha_policy != "default" && mip_alpha_policy != "separate" &&
        mip_alpha_policy != "preserve_coverage") {
        return encode_error(job, "unsupported mip_alpha_policy " + job.mip_alpha_policy);
    }
    const std::string dds_alpha_mode = lower_copy(job.dds_alpha_mode);
    if (dds_alpha_mode != "unknown" && dds_alpha_mode != "straight" &&
        dds_alpha_mode != "premultiplied" && dds_alpha_mode != "opaque" &&
        dds_alpha_mode != "custom") {
        return encode_error(job, "unsupported dds_alpha_mode " + job.dds_alpha_mode);
    }

    const DirectX::WIC_FLAGS wic_flags = source_policy_wic_flags(source_color_policy);

    DirectX::ScratchImage source_image;
    DirectX::TexMetadata source_metadata{};
    HRESULT hr = DirectX::LoadFromWICFile(win32_file_path(job.input).c_str(), wic_flags, &source_metadata, source_image);
    if (FAILED(hr)) {
        return encode_error(job, hresult_message("LoadFromWICFile", hr));
    }
    const DirectX::Image* image = source_image.GetImage(0, 0, 0);
    if (!image) {
        return encode_error(job, "input image has no first frame");
    }

    DirectX::ScratchImage* working = &source_image;
    DirectX::ScratchImage assumed_srgb_rgba;
    if (source_color_policy == "assume_srgb") {
        if (image->format != DXGI_FORMAT_R8G8B8A8_UNORM && image->format != DXGI_FORMAT_R8G8B8A8_UNORM_SRGB) {
            hr = DirectX::Convert(
                *image,
                DXGI_FORMAT_R8G8B8A8_UNORM,
                DirectX::TEX_FILTER_DEFAULT,
                DirectX::TEX_THRESHOLD_DEFAULT,
                assumed_srgb_rgba
            );
            if (FAILED(hr)) {
                return encode_error(job, hresult_message("Convert assume_srgb", hr));
            }
            working = &assumed_srgb_rgba;
        }
        working->OverrideFormat(DXGI_FORMAT_R8G8B8A8_UNORM_SRGB);
        image = working->GetImage(0, 0, 0);
        if (!image) {
            return encode_error(job, "assumed sRGB image is empty");
        }
    }

    const DXGI_FORMAT intermediate_format = intermediate_format_for_target(target_format, image->format);
    DirectX::ScratchImage converted;
    if (image->format != intermediate_format) {
        unsigned int convert_flags = static_cast<unsigned int>(mip_filter_flags(job));
        if ((target_format == DXGI_FORMAT_BC4_SNORM || target_format == DXGI_FORMAT_BC5_SNORM) &&
            intermediate_format == DXGI_FORMAT_R16G16B16A16_FLOAT &&
            DirectX::FormatDataType(image->format) == DirectX::FORMAT_TYPE_UNORM) {
            convert_flags |= static_cast<unsigned int>(DirectX::TEX_FILTER_FLOAT_X2BIAS);
        }
        hr = DirectX::Convert(
            *image,
            intermediate_format,
            static_cast<DirectX::TEX_FILTER_FLAGS>(convert_flags),
            DirectX::TEX_THRESHOLD_DEFAULT,
            converted
        );
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("Convert", hr));
        }
        working = &converted;
        image = working->GetImage(0, 0, 0);
    }
    if (!image) {
        return encode_error(job, "converted image is empty");
    }

    DirectX::ScratchImage resized;
    const size_t target_width = job.width > 0 ? static_cast<size_t>(job.width) : image->width;
    const size_t target_height = job.height > 0 ? static_cast<size_t>(job.height) : image->height;
    if (target_width == 0 || target_height == 0) {
        return encode_error(job, "target dimensions must be positive");
    }
    if (target_width != image->width || target_height != image->height) {
        hr = DirectX::Resize(*image, target_width, target_height, mip_filter_flags(job), resized);
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("Resize", hr));
        }
        working = &resized;
        image = working->GetImage(0, 0, 0);
    }
    if (!image) {
        return encode_error(job, "resized image is empty");
    }

    DirectX::ScratchImage mip_chain;
    const size_t max_mips = maximum_mip_count(target_width, target_height);
    const size_t requested_mips = job.mip_count == 0
        ? max_mips
        : std::min(max_mips, static_cast<size_t>(std::max(1, job.mip_count)));
    if (requested_mips > 1) {
        hr = DirectX::GenerateMipMaps(*image, mip_filter_flags(job), requested_mips, mip_chain);
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("GenerateMipMaps", hr));
        }
        working = &mip_chain;
    }
    if (job.renormalize_normals) {
        renormalize_normal_mips(*working);
    }

    DirectX::ScratchImage coverage_adjusted;
    if (mip_alpha_policy == "preserve_coverage" && working->GetMetadata().mipLevels > 1) {
        const DirectX::TexMetadata& metadata = working->GetMetadata();
        hr = coverage_adjusted.Initialize(metadata);
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("Initialize alpha coverage chain", hr));
        }
        for (size_t item = 0; item < metadata.arraySize; ++item) {
            const DirectX::Image* base = working->GetImage(0, item, 0);
            if (!base) {
                return encode_error(job, "alpha coverage source image is empty");
            }
            hr = DirectX::ScaleMipMapsAlphaForCoverage(
                base,
                metadata.mipLevels,
                metadata,
                item,
                job.alpha_coverage_reference,
                coverage_adjusted
            );
            if (FAILED(hr)) {
                return encode_error(job, hresult_message("ScaleMipMapsAlphaForCoverage", hr));
            }
        }
        working = &coverage_adjusted;
    }

    DirectX::ScratchImage compressed_or_final;
    DirectX::ScratchImage* final_image = working;
    if (DirectX::IsCompressed(target_format)) {
        if (target_format == DXGI_FORMAT_BC7_UNORM || target_format == DXGI_FORMAT_BC7_UNORM_SRGB) {
            hr = compress_bc7_repeated_blocks(
                *working, target_format, compressed_or_final,
                job.bc7_quick ? DirectX::TEX_COMPRESS_BC7_QUICK : DirectX::TEX_COMPRESS_DEFAULT);
        } else {
            hr = DirectX::Compress(
                working->GetImages(),
                working->GetImageCount(),
                working->GetMetadata(),
                target_format,
                DirectX::TEX_COMPRESS_PARALLEL,
                DirectX::TEX_THRESHOLD_DEFAULT,
                compressed_or_final
            );
        }
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("Compress", hr));
        }
        final_image = &compressed_or_final;
    } else if (working->GetMetadata().format != target_format) {
        hr = DirectX::Convert(
            working->GetImages(),
            working->GetImageCount(),
            working->GetMetadata(),
            target_format,
            mip_filter_flags(job),
            DirectX::TEX_THRESHOLD_DEFAULT,
            compressed_or_final
        );
        if (FAILED(hr)) {
            return encode_error(job, hresult_message("Final Convert", hr));
        }
        final_image = &compressed_or_final;
    }

    DirectX::TexMetadata output_metadata = final_image->GetMetadata();
    output_metadata.SetAlphaMode(alpha_mode_from_name(dds_alpha_mode));
    const DirectX::DDS_FLAGS dds_flags = output_metadata.GetAlphaMode() == DirectX::TEX_ALPHA_MODE_UNKNOWN
        ? DirectX::DDS_FLAGS_NONE
        : DirectX::DDS_FLAGS_FORCE_DX10_EXT_MISC2;

    std::error_code ec;
    const auto output_path = win32_file_path(job.output);
    fs::create_directories(fs::path(output_path).parent_path(), ec);
    hr = DirectX::SaveToDDSFile(
        final_image->GetImages(),
        final_image->GetImageCount(),
        output_metadata,
        dds_flags,
        output_path.c_str()
    );
    const auto elapsed = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - started
    ).count();
    if (FAILED(hr)) {
        return encode_error(job, hresult_message("SaveToDDSFile", hr));
    }

    std::error_code size_error;
    const auto output_byte_size = fs::file_size(fs::path(win32_file_path(job.output)), size_error);
    std::ostringstream out;
    out << "{"
        << "\"status\":\"encoded\","
        << "\"protocol_version\":2,"
        << "\"backend\":\"directxtex_native_0.2\","
        << "\"native_backend\":\"directxtex\","
        << "\"source_path\":\"" << json_escape(wide_to_utf8(job.input)) << "\","
        << "\"output_path\":\"" << json_escape(wide_to_utf8(job.output)) << "\","
        << "\"format\":\"" << dxgi_format_name(output_metadata.format) << "\","
        << "\"requested_format\":\"" << json_escape(job.format) << "\","
        << "\"dxgi_format\":" << static_cast<unsigned int>(output_metadata.format) << ","
        << "\"compressed\":" << (DirectX::IsCompressed(output_metadata.format) ? "true" : "false") << ","
        << "\"compressed_family\":\"" << json_escape(bc_family(output_metadata.format)) << "\","
        << "\"srgb\":" << (is_srgb_format(output_metadata.format) ? "true" : "false") << ","
        << "\"width\":" << output_metadata.width << ","
        << "\"height\":" << output_metadata.height << ","
        << "\"mip_count\":" << output_metadata.mipLevels << ","
        << "\"source_color_policy\":\"" << json_escape(source_color_policy) << "\","
        << "\"mip_alpha_policy\":\"" << json_escape(mip_alpha_policy) << "\","
        << "\"alpha_coverage_reference\":" << job.alpha_coverage_reference << ","
        << "\"dds_alpha_mode\":\"" << alpha_mode_name(output_metadata.GetAlphaMode()) << "\","
        << "\"output_byte_size\":" << (size_error ? 0 : output_byte_size) << ","
        << "\"encode_ms\":" << elapsed
        << "}";
    return out.str();
}

static std::string encode_dds_guarded(const EncodeJob& job) {
    try {
        return encode_dds_job(job);
    } catch (const std::exception& exc) {
        record_caught_exception("batch_encode_item_exception", "encode_dds", exc.what());
        return exception_item_json(job.input, job.output, "encode_dds", exc.what());
    } catch (...) {
        record_caught_exception("batch_encode_item_exception", "encode_dds", "unknown native exception");
        return exception_item_json(job.input, job.output, "encode_dds", "unknown native exception");
    }
}

static int batch_encode_json(const fs::path& job_file, const fs::path& report_file) {
    const std::vector<EncodeJob> jobs = parse_encode_jobs(read_text_file(job_file));
    cdmw_native_diag::event(
        "batch_encode_start",
        {
            {"job_file", cdmw_native_diag::path_to_utf8(job_file)},
            {"report_file", cdmw_native_diag::path_to_utf8(report_file)},
            {"batch_size", std::to_string(jobs.size())},
        }
    );
    std::ostringstream report;
    report << "{\"status\":\"ok\",\"protocol_version\":2,\"backend\":\"directxtex_native_0.2\","
        << "\"batch_size\":" << jobs.size() << ",\"items\":[";
    bool any_error = false;
    for (size_t index = 0; index < jobs.size(); ++index) {
        if (index) report << ",";
        const std::string item = encode_dds_guarded(jobs[index]);
        if (item.find("\"status\":\"error\"") != std::string::npos) any_error = true;
        report << item;
    }
    report << "]}";
    if (!write_text_file(report_file, report.str())) {
        std::cerr << "failed to write report: " << report_file << "\n";
        cdmw_native_diag::event(
            "batch_encode_error",
            {{"reason", "failed to write report"}, {"report_file", cdmw_native_diag::path_to_utf8(report_file)}}
        );
        return 3;
    }
    cdmw_native_diag::event(
        "batch_encode_complete",
        {{"batch_size", std::to_string(jobs.size())}, {"any_error", any_error ? "true" : "false"}}
    );
    std::cout << report.str() << "\n";
    return any_error ? 2 : 0;
}

int batch_encode_json_guarded(const fs::path& job_file, const fs::path& report_file) {
    try {
        return batch_encode_json(job_file, report_file);
    } catch (const std::exception& exc) {
        record_caught_exception("batch_encode_exception", "batch_encode_json", exc.what());
        return write_batch_exception_report(report_file, "batch_encode_json", exc.what());
    } catch (...) {
        record_caught_exception("batch_encode_exception", "batch_encode_json", "unknown native exception");
        return write_batch_exception_report(report_file, "batch_encode_json", "unknown native exception");
    }
}
