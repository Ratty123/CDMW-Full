#include "texture_tool_internal.h"

#include <wincodec.h>

#include <chrono>
#include <cstring>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

namespace fs = std::filesystem;

namespace {

bool encoded_ok(const std::string& report) {
    return report.find("\"status\":\"encoded\"") != std::string::npos;
}

bool decoded_ok(const std::string& report) {
    return report.find("\"status\":\"decoded\"") != std::string::npos;
}

// The raw container must hold exactly the pixels the PNG holds.
const char* raw_rgba8_matches_png(const PreviewJob& png_job) {
    PreviewJob raw_job = png_job;
    raw_job.output = png_job.output + L".rgba";
    raw_job.output_container = "rgba8_raw";
    const std::string report = decode_preview_job(raw_job);
    if (!decoded_ok(report) || report.find("\"output_container\":\"rgba8_raw\"") == std::string::npos) {
        return "decode_rgba8_raw";
    }
    DirectX::ScratchImage png_pixels;
    DirectX::TexMetadata png_metadata{};
    const HRESULT hr = DirectX::LoadFromWICFile(
        png_job.output.c_str(),
        DirectX::WIC_FLAGS_FORCE_RGB | DirectX::WIC_FLAGS_IGNORE_SRGB,
        &png_metadata,
        png_pixels
    );
    const DirectX::Image* png_frame = FAILED(hr) ? nullptr : png_pixels.GetImage(0, 0, 0);
    if (!png_frame || png_frame->format != DXGI_FORMAT_R8G8B8A8_UNORM) return "load_rgba8_raw_reference";
    std::ifstream stream(fs::path(raw_job.output), std::ios::binary);
    const std::vector<char> raw((std::istreambuf_iterator<char>(stream)), std::istreambuf_iterator<char>());
    const size_t row_bytes = png_frame->width * 4;
    const uint64_t payload_bytes = static_cast<uint64_t>(row_bytes) * png_frame->height;
    const uint32_t fields[4] = {
        1u, static_cast<uint32_t>(png_frame->width), static_cast<uint32_t>(png_frame->height), 4u,
    };
    if (raw.size() != 32 + payload_bytes
        || std::memcmp(raw.data(), "CDMWRGBA", 8) != 0
        || std::memcmp(raw.data() + 8, fields, sizeof(fields)) != 0
        || std::memcmp(raw.data() + 24, &payload_bytes, sizeof(payload_bytes)) != 0) {
        return "rgba8_raw_header";
    }
    for (size_t y = 0; y < png_frame->height; ++y) {
        if (std::memcmp(raw.data() + 32 + y * row_bytes, png_frame->pixels + y * png_frame->rowPitch, row_bytes) != 0) {
            return "rgba8_raw_pixels";
        }
    }
    return nullptr;
}

}  // namespace

static const char* write_color_source_png(const fs::path& source_png) {
    DirectX::ScratchImage color_source;
    HRESULT hr = color_source.Initialize2D(DXGI_FORMAT_R8G8B8A8_UNORM, 32, 32, 1, 1);
    if (FAILED(hr)) return "initialize_color_source";
    const DirectX::Image* color_frame = color_source.GetImage(0, 0, 0);
    if (!color_frame) return "get_color_frame";
    for (size_t y = 0; y < color_frame->height; ++y) {
        uint8_t* row = color_frame->pixels + y * color_frame->rowPitch;
        for (size_t x = 0; x < color_frame->width; ++x) {
            uint8_t* pixel = row + x * 4;
            pixel[0] = static_cast<uint8_t>((x * 17 + y * 3) & 0xff);
            pixel[1] = static_cast<uint8_t>((x * 5 + y * 13) & 0xff);
            pixel[2] = static_cast<uint8_t>((x * 11 + y * 7) & 0xff);
            pixel[3] = static_cast<uint8_t>(((x / 4 + y / 4) % 2) ? 255 : 32);
        }
    }

    hr = DirectX::SaveToWICFile(
        *color_frame,
        DirectX::WIC_FLAGS_NONE,
        GUID_ContainerFormatPng,
        source_png.c_str(),
        nullptr
    );
    if (FAILED(hr)) return "save_source_png";
    return nullptr;
}

static const char* assumed_srgb_policy_failure(const fs::path& root) {
    constexpr uint8_t untagged_png_bytes[] = {
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
        0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
        0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
        0x08, 0x06, 0x00, 0x00, 0x00, 0x1f, 0x15, 0xc4,
        0x89, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x44, 0x41,
        0x54, 0x78, 0x9c, 0x63, 0x68, 0x70, 0x50, 0x10,
        0x04, 0x00, 0x03, 0x16, 0x00, 0xf2, 0xc0, 0xb4,
        0x97, 0xe4, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45,
        0x4e, 0x44, 0xae, 0x42, 0x60, 0x82,
    };
    const fs::path untagged_png = root / L"untagged-source.png";
    if (!write_text_file(
            untagged_png,
            std::string(
                reinterpret_cast<const char*>(untagged_png_bytes),
                sizeof(untagged_png_bytes)
            ))) {
        return "write_untagged_source_png";
    }

    EncodeJob assumed_srgb_job;
    assumed_srgb_job.input = untagged_png.wstring();
    assumed_srgb_job.output = (root / L"assumed-srgb.dds").wstring();
    assumed_srgb_job.format = "R8G8B8A8_UNORM_SRGB";
    assumed_srgb_job.source_color_policy = "assume_srgb";
    if (!encoded_ok(encode_dds_job(assumed_srgb_job))) {
        return "encode_assumed_srgb";
    }
    DirectX::ScratchImage assumed_srgb;
    DirectX::TexMetadata assumed_srgb_metadata{};
    const HRESULT hr = DirectX::LoadFromDDSFile(
        assumed_srgb_job.output.c_str(),
        DirectX::DDS_FLAGS_NONE,
        &assumed_srgb_metadata,
        assumed_srgb
    );
    if (FAILED(hr) || assumed_srgb_metadata.format != DXGI_FORMAT_R8G8B8A8_UNORM_SRGB) {
        return "load_assumed_srgb";
    }
    const DirectX::Image* assumed_srgb_frame = assumed_srgb.GetImage(0, 0, 0);
    if (!assumed_srgb_frame) return "get_assumed_srgb_frame";
    constexpr uint8_t expected_assumed_srgb[] = {128, 64, 32, 17};
    for (size_t channel = 0; channel < 4; ++channel) {
        if (assumed_srgb_frame->pixels[channel] != expected_assumed_srgb[channel]) {
            return "compare_assumed_srgb_numeric_bytes";
        }
    }
    return nullptr;
}

static const char* repeated_bc7_failure() {
    struct Case { size_t width, height; bool srgb; };
    // Odd/narrow images exercise DirectXTex's partial-block padding at every mip.
    const Case cases[] = {{13, 11, false}, {13, 11, true}, {1, 17, false},
                          {18, 2, true}, {3, 3, false}, {12, 4, false}, {12, 4, true}};
    for (const auto& item : cases) {
        const auto input_format = item.srgb ? DXGI_FORMAT_R8G8B8A8_UNORM_SRGB : DXGI_FORMAT_R8G8B8A8_UNORM;
        const auto output_format = item.srgb ? DXGI_FORMAT_BC7_UNORM_SRGB : DXGI_FORMAT_BC7_UNORM;
        DirectX::ScratchImage source;
        HRESULT hr = source.Initialize2D(input_format, item.width, item.height, 1, 1);
        if (FAILED(hr)) return "initialize_repeated_bc7";
        const auto& frame = source.GetImages()[0];
        for (size_t y = 0; y < frame.height; ++y) {
            for (size_t x = 0; x < frame.width; ++x) {
                uint8_t* pixel = frame.pixels + y * frame.rowPitch + x * 4;
                pixel[0] = static_cast<uint8_t>(((x % 12) * 17 + (y % 20) * 3) & 255);
                pixel[1] = static_cast<uint8_t>(((x % 12) * 5 + (y % 20) * 13) & 255);
                pixel[2] = static_cast<uint8_t>(((x % 12) * 11 + (y % 20) * 7) & 255);
                pixel[3] = static_cast<uint8_t>(((x % 12) * 23 + (y % 20) * 29) & 255);
            }
        }
        DirectX::ScratchImage mips, reference, repeated;
        hr = DirectX::GenerateMipMaps(frame, DirectX::TEX_FILTER_DEFAULT, 0, mips);
        if (FAILED(hr)) return "mips_repeated_bc7";
        hr = DirectX::Compress(mips.GetImages(), mips.GetImageCount(), mips.GetMetadata(), output_format,
                               DirectX::TEX_COMPRESS_PARALLEL, DirectX::TEX_THRESHOLD_DEFAULT, reference);
        if (FAILED(hr)) return "reference_repeated_bc7";
        hr = compress_bc7_repeated_blocks(mips, output_format, repeated);
        if (FAILED(hr)) return "compress_repeated_bc7";
        if (reference.GetPixelsSize() != repeated.GetPixelsSize() ||
            std::memcmp(reference.GetPixels(), repeated.GetPixels(), reference.GetPixelsSize()) != 0) {
            return "compare_repeated_bc7_bytes";
        }
        DirectX::ScratchImage quick_reference, quick_repeated;
        hr = DirectX::Compress(mips.GetImages(), mips.GetImageCount(), mips.GetMetadata(), output_format,
                               static_cast<DirectX::TEX_COMPRESS_FLAGS>(
                                   static_cast<unsigned int>(DirectX::TEX_COMPRESS_PARALLEL) |
                                   static_cast<unsigned int>(DirectX::TEX_COMPRESS_BC7_QUICK)),
                               DirectX::TEX_THRESHOLD_DEFAULT, quick_reference);
        if (FAILED(hr)) return "reference_quick_bc7";
        hr = compress_bc7_repeated_blocks(mips, output_format, quick_repeated, DirectX::TEX_COMPRESS_BC7_QUICK);
        if (FAILED(hr)) return "compress_quick_bc7";
        if (quick_reference.GetPixelsSize() != quick_repeated.GetPixelsSize() ||
            std::memcmp(quick_reference.GetPixels(), quick_repeated.GetPixels(), quick_reference.GetPixelsSize()) != 0) {
            return "compare_quick_bc7_bytes";
        }
        if (item.width == 12 && item.height == 4) {
            // Cross the chunk boundary without making the startup/package
            // self-test recompress tens of thousands of identical reference blocks.
            DirectX::ScratchImage tiled, tiled_result;
            hr = tiled.Initialize2D(input_format, 1024, 2052, 1, 1);
            if (FAILED(hr)) return "initialize_chunked_bc7";
            const auto& large = tiled.GetImages()[0];
            const size_t columns = large.width / 4;
            const size_t blocks = columns * (large.height / 4);
            for (size_t index = 0; index < blocks; ++index) {
                for (size_t row = 0; row < 4; ++row) {
                    std::memcpy(large.pixels + ((index / columns) * 4 + row) * large.rowPitch + (index % columns) * 16,
                                frame.pixels + row * frame.rowPitch + (index % 3) * 16, 16);
                }
            }
            hr = compress_bc7_repeated_blocks(tiled, output_format, tiled_result);
            if (FAILED(hr)) return "compress_chunked_bc7";
            for (size_t index = 0; index < blocks; ++index) {
                if (std::memcmp(tiled_result.GetPixels() + index * 16, reference.GetPixels() + (index % 3) * 16, 16) != 0) {
                    return "compare_chunked_bc7_bytes";
                }
            }
        }
    }
    return nullptr;
}

bool texture_codec_self_test(std::string& failed_component) {
    if (win32_file_path(L"C:\\cache\\.\\maps\\..\\base.dds") != L"\\\\?\\C:\\cache\\base.dds" ||
        win32_file_path(L"\\\\server\\share\\base.dds") != L"\\\\?\\UNC\\server\\share\\base.dds" ||
        win32_file_path(L"\\\\?\\C:\\cache\\base.dds") != L"\\\\?\\C:\\cache\\base.dds" ||
        win32_file_path(L"//?/C:/cache/base.dds") != L"\\\\?\\C:\\cache\\base.dds") {
        failed_component = "win32_file_paths";
        return false;
    }
    const auto nonce = std::chrono::steady_clock::now().time_since_epoch().count();
    const fs::path root = fs::temp_directory_path() /
        (L"cd_texture_dx_self_test_" + std::to_wstring(nonce));
    std::error_code ec;
    fs::create_directories(root, ec);
    if (ec) {
        failed_component = "create_temp_directory";
        return false;
    }

    auto finish = [&](bool ok, const char* component) {
        if (!ok) failed_component = component;
        std::error_code cleanup_error;
        fs::remove_all(root, cleanup_error);
        return ok;
    };

    const fs::path source_png = root / L"source.png";
    if (const char* failure = write_color_source_png(source_png)) return finish(false, failure);
    if (const char* failure = assumed_srgb_policy_failure(root)) return finish(false, failure);
    if (const char* failure = repeated_bc7_failure()) return finish(false, failure);
    HRESULT hr = S_OK;

    EncodeJob linear_job;
    linear_job.input = source_png.wstring();
    linear_job.output = (root / L"linear.dds").wstring();
    linear_job.format = "BC7_UNORM";
    linear_job.mip_count = 6;
    linear_job.mip_alpha_policy = "separate";
    linear_job.dds_alpha_mode = "opaque";
    if (!encoded_ok(encode_dds_job(linear_job))) {
        return finish(false, "encode_bc7_linear_separate_alpha");
    }

    EncodeJob srgb_job;
    srgb_job.input = source_png.wstring();
    srgb_job.output = (root / L"srgb.dds").wstring();
    srgb_job.format = "BC7_UNORM_SRGB";
    srgb_job.mip_count = 6;
    srgb_job.source_color_policy = "ignore_srgb_metadata";
    srgb_job.mip_alpha_policy = "preserve_coverage";
    srgb_job.alpha_coverage_reference = 0.5f;
    srgb_job.dds_alpha_mode = "straight";
    if (!encoded_ok(encode_dds_job(srgb_job))) {
        return finish(false, "encode_bc7_srgb_coverage");
    }

    DirectX::ScratchImage inspected;
    DirectX::TexMetadata inspected_metadata{};
    hr = DirectX::LoadFromDDSFile(
        srgb_job.output.c_str(),
        DirectX::DDS_FLAGS_NONE,
        &inspected_metadata,
        inspected
    );
    if (FAILED(hr)) return finish(false, "load_bc7_srgb");
    if (inspected_metadata.format != DXGI_FORMAT_BC7_UNORM_SRGB) {
        return finish(false, "inspect_bc7_srgb_format");
    }
    if (inspected_metadata.width != 32 || inspected_metadata.height != 32) {
        return finish(false, "inspect_bc7_srgb_dimensions");
    }
    if (inspected_metadata.mipLevels != 6) {
        return finish(false, "inspect_bc7_srgb_mips");
    }
    if (inspected_metadata.GetAlphaMode() != DirectX::TEX_ALPHA_MODE_STRAIGHT) {
        return finish(false, "inspect_bc7_srgb_alpha_mode");
    }

    PreviewJob mip_job;
    mip_job.input = srgb_job.output;
    mip_job.output = (root / L"mip3.png").wstring();
    mip_job.max_dimension = 0;
    mip_job.requested_mip = 3;
    mip_job.output_pixel_type = "rgba8";
    if (!decoded_ok(decode_preview_job(mip_job)) || !fs::is_regular_file(fs::path(mip_job.output))) {
        return finish(false, "decode_selected_mip");
    }

    PreviewJob full_job = mip_job;
    full_job.output = (root / L"mip0.png").wstring();
    full_job.requested_mip = 0;
    if (!decoded_ok(decode_preview_job(full_job))) return finish(false, "decode_full_mip");
    for (const PreviewJob& png_job : {full_job, mip_job}) {
        if (const char* failure = raw_rgba8_matches_png(png_job)) return finish(false, failure);
    }

    DirectX::ScratchImage gray_source;
    hr = gray_source.Initialize2D(DXGI_FORMAT_R16_UNORM, 16, 16, 1, 1);
    if (FAILED(hr)) return finish(false, "initialize_gray16_source");
    const DirectX::Image* gray_frame = gray_source.GetImage(0, 0, 0);
    if (!gray_frame) return finish(false, "get_gray16_frame");
    for (size_t y = 0; y < gray_frame->height; ++y) {
        auto* row = reinterpret_cast<uint16_t*>(gray_frame->pixels + y * gray_frame->rowPitch);
        for (size_t x = 0; x < gray_frame->width; ++x) {
            row[x] = static_cast<uint16_t>((x * 4096 + y * 257) & 0xffff);
        }
    }
    const fs::path gray_dds = root / L"gray16.dds";
    hr = DirectX::SaveToDDSFile(
        gray_source.GetImages(),
        gray_source.GetImageCount(),
        gray_source.GetMetadata(),
        DirectX::DDS_FLAGS_NONE,
        gray_dds.c_str()
    );
    if (FAILED(hr)) return finish(false, "save_gray16_dds");

    PreviewJob gray_job;
    gray_job.input = gray_dds.wstring();
    gray_job.output = (root / L"gray16.png").wstring();
    gray_job.max_dimension = 0;
    gray_job.output_pixel_type = "gray16";
    if (!decoded_ok(decode_preview_job(gray_job))) {
        return finish(false, "decode_gray16");
    }
    DirectX::ScratchImage gray_roundtrip;
    DirectX::TexMetadata gray_metadata{};
    hr = DirectX::LoadFromWICFile(
        gray_job.output.c_str(),
        DirectX::WIC_FLAGS_NONE,
        &gray_metadata,
        gray_roundtrip
    );
    if (FAILED(hr) || gray_metadata.format != DXGI_FORMAT_R16_UNORM) {
        return finish(false, "inspect_gray16_png");
    }
    gray_job.output_container = "rgba8_raw";
    if (decoded_ok(decode_preview_job(gray_job))) {
        return finish(false, "rgba8_raw_refuses_gray16");
    }

    for (DXGI_FORMAT fmt : {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, DXGI_FORMAT_B8G8R8X8_UNORM_SRGB}) {
        DirectX::ScratchImage srgb_uncomp;
        hr = srgb_uncomp.Initialize2D(fmt, 4, 4, 1, 1);
        if (FAILED(hr)) return finish(false, "initialize_uncomp_srgb");
        const DirectX::Image* frame = srgb_uncomp.GetImage(0, 0, 0);
        if (!frame) return finish(false, "get_uncomp_srgb_frame");
        for (size_t y = 0; y < frame->height; ++y) {
            uint8_t* row = frame->pixels + y * frame->rowPitch;
            for (size_t x = 0; x < frame->width; ++x) {
                uint8_t* px = row + x * 4;
                if (fmt == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB) {
                    px[0] = 64; px[1] = 128; px[2] = 200; px[3] = 0;
                } else {
                    px[0] = 200; px[1] = 128; px[2] = 64; px[3] = 255;
                }
            }
        }
        const fs::path dds_path = root / (fmt == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB ? L"bgrx_srgb.dds" : L"rgba_srgb.dds");
        const fs::path png_path = root / (fmt == DXGI_FORMAT_B8G8R8X8_UNORM_SRGB ? L"bgrx_srgb.png" : L"rgba_srgb.png");
        hr = DirectX::SaveToDDSFile(srgb_uncomp.GetImages(), srgb_uncomp.GetImageCount(), srgb_uncomp.GetMetadata(), DirectX::DDS_FLAGS_NONE, dds_path.c_str());
        if (FAILED(hr)) return finish(false, "save_uncomp_srgb_dds");
        PreviewJob srgb_preview;
        srgb_preview.input = dds_path.wstring();
        srgb_preview.output = png_path.wstring();
        srgb_preview.max_dimension = 0;
        srgb_preview.output_pixel_type = "rgba8";
        if (!decoded_ok(decode_preview_job(srgb_preview))) {
            return finish(false, "decode_uncomp_srgb");
        }
        DirectX::ScratchImage decoded;
        DirectX::TexMetadata dec_meta{};
        hr = DirectX::LoadFromWICFile(
            png_path.c_str(),
            DirectX::WIC_FLAGS_FORCE_RGB | DirectX::WIC_FLAGS_IGNORE_SRGB,
            &dec_meta,
            decoded
        );
        if (FAILED(hr)) return finish(false, "load_uncomp_srgb_png");
        const DirectX::Image* dec_frame = decoded.GetImage(0, 0, 0);
        if (!dec_frame || dec_frame->format != DXGI_FORMAT_R8G8B8A8_UNORM) {
            return finish(false, "get_dec_uncomp_srgb_frame");
        }
        if (dec_frame->pixels[0] != 200 || dec_frame->pixels[1] != 128 || dec_frame->pixels[2] != 64 || dec_frame->pixels[3] != 255) {
            return finish(false, "uncomp_srgb_pixel_fidelity");
        }
    }

    {
        const fs::path bc7_png = root / L"bc7_srgb_src.png";
        const fs::path bc7_dds = root / L"bc7_srgb_src.dds";
        const fs::path bc7_out = root / L"bc7_srgb_dec.png";
        DirectX::ScratchImage bc7_src;
        hr = bc7_src.Initialize2D(DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, 8, 8, 1, 1);
        if (FAILED(hr)) return finish(false, "initialize_bc7_srgb_fidelity");
        const DirectX::Image* bc7_frame = bc7_src.GetImage(0, 0, 0);
        if (!bc7_frame) return finish(false, "get_bc7_srgb_fidelity_frame");
        for (size_t y = 0; y < bc7_frame->height; ++y) {
            uint8_t* row = bc7_frame->pixels + y * bc7_frame->rowPitch;
            for (size_t x = 0; x < bc7_frame->width; ++x) {
                uint8_t* px = row + x * 4;
                px[0] = 128; px[1] = 128; px[2] = 128; px[3] = 255;
            }
        }
        hr = DirectX::SaveToWICFile(*bc7_frame, DirectX::WIC_FLAGS_NONE, GUID_ContainerFormatPng, bc7_png.c_str(), nullptr);
        if (FAILED(hr)) return finish(false, "save_bc7_srgb_fidelity_src");
        EncodeJob bc7_enc;
        bc7_enc.input = bc7_png.wstring();
        bc7_enc.output = bc7_dds.wstring();
        bc7_enc.format = "BC7_UNORM_SRGB";
        bc7_enc.mip_count = 1;
        bc7_enc.source_color_policy = "assume_srgb";
        if (!encoded_ok(encode_dds_job(bc7_enc))) {
            return finish(false, "encode_bc7_srgb_fidelity");
        }
        PreviewJob bc7_dec;
        bc7_dec.input = bc7_dds.wstring();
        bc7_dec.output = bc7_out.wstring();
        bc7_dec.max_dimension = 0;
        bc7_dec.output_pixel_type = "rgba8";
        if (!decoded_ok(decode_preview_job(bc7_dec))) {
            return finish(false, "decode_bc7_srgb_fidelity");
        }
        DirectX::ScratchImage bc7_decoded;
        DirectX::TexMetadata bc7_dec_meta{};
        hr = DirectX::LoadFromWICFile(
            bc7_out.c_str(),
            DirectX::WIC_FLAGS_FORCE_RGB | DirectX::WIC_FLAGS_IGNORE_SRGB,
            &bc7_dec_meta,
            bc7_decoded
        );
        if (FAILED(hr)) return finish(false, "load_bc7_srgb_fidelity_png");
        const DirectX::Image* dec_frame = bc7_decoded.GetImage(0, 0, 0);
        if (!dec_frame || dec_frame->format != DXGI_FORMAT_R8G8B8A8_UNORM) {
            return finish(false, "get_dec_bc7_srgb_fidelity_frame");
        }
        if (dec_frame->pixels[0] < 124 || dec_frame->pixels[0] > 132
            || dec_frame->pixels[1] < 124 || dec_frame->pixels[1] > 132
            || dec_frame->pixels[2] < 124 || dec_frame->pixels[2] > 132) {
            return finish(false, "bc7_srgb_pixel_fidelity");
        }
    }

    // Wave 1 C1: assume_srgb on PNG carrying gAMA=100000 (from non-sRGB DDS preview) must not double-gamma.
    {
        const fs::path linear_dds = root / L"gama_src.dds";
        const fs::path gama_png = root / L"gama_100000.png";
        const fs::path reencoded_dds = root / L"gama_assume_srgb.dds";
        const fs::path redecoded_png = root / L"gama_redecoded.png";
        DirectX::ScratchImage lin_img;
        hr = lin_img.Initialize2D(DXGI_FORMAT_R8G8B8A8_UNORM, 8, 8, 1, 1);
        if (FAILED(hr)) return finish(false, "init_gama_src");
        std::memset(lin_img.GetPixels(), 128, lin_img.GetPixelsSize());
        for (size_t i = 0; i < 64; ++i) lin_img.GetPixels()[i * 4 + 3] = 255;
        hr = DirectX::SaveToDDSFile(lin_img.GetImages(), lin_img.GetImageCount(), lin_img.GetMetadata(), DirectX::DDS_FLAGS_NONE, linear_dds.c_str());
        if (FAILED(hr)) return finish(false, "save_gama_dds");
        PreviewJob dec_lin;
        dec_lin.input = linear_dds.wstring();
        dec_lin.output = gama_png.wstring();
        dec_lin.max_dimension = 0;
        if (!decoded_ok(decode_preview_job(dec_lin))) return finish(false, "decode_gama_png");
        EncodeJob enc_srgb;
        enc_srgb.input = gama_png.wstring();
        enc_srgb.output = reencoded_dds.wstring();
        enc_srgb.format = "BC7_UNORM_SRGB";
        enc_srgb.mip_count = 1;
        enc_srgb.source_color_policy = "assume_srgb";
        if (!encoded_ok(encode_dds_job(enc_srgb))) return finish(false, "encode_gama_assume_srgb");
        PreviewJob dec_srgb;
        dec_srgb.input = reencoded_dds.wstring();
        dec_srgb.output = redecoded_png.wstring();
        dec_srgb.max_dimension = 0;
        dec_srgb.srgb = "off";
        if (!decoded_ok(decode_preview_job(dec_srgb))) return finish(false, "decode_gama_redecoded");
        DirectX::ScratchImage checked;
        DirectX::TexMetadata checked_meta{};
        hr = DirectX::LoadFromWICFile(redecoded_png.c_str(), DirectX::WIC_FLAGS_FORCE_RGB | DirectX::WIC_FLAGS_IGNORE_SRGB, &checked_meta, checked);
        const DirectX::Image* cframe = FAILED(hr) ? nullptr : checked.GetImage(0, 0, 0);
        if (!cframe || cframe->pixels[0] < 124 || cframe->pixels[0] > 132) {
            return finish(false, "assume_srgb_gama_100000");
        }
    }

    // Wave 1 C2: BC5_SNORM negative/neutral/positive preservation.
    {
        const fs::path snorm_png = root / L"snorm_src.png";
        const fs::path snorm_dds = root / L"snorm_out.dds";
        const fs::path snorm_dec = root / L"snorm_dec.png";
        DirectX::ScratchImage src;
        hr = src.Initialize2D(DXGI_FORMAT_R8G8B8A8_UNORM, 4, 4, 1, 1);
        if (FAILED(hr)) return finish(false, "init_bc5_snorm");
        const DirectX::Image* sframe = src.GetImage(0, 0, 0);
        for (size_t y = 0; y < 4; ++y) {
            uint8_t* row = sframe->pixels + y * sframe->rowPitch;
            for (size_t x = 0; x < 4; ++x) {
                uint8_t* px = row + x * 4;
                px[0] = (x == 0) ? 0 : ((x == 1) ? 128 : 255);
                px[1] = 128;
                px[2] = 255;
                px[3] = 255;
            }
        }
        hr = DirectX::SaveToWICFile(*sframe, DirectX::WIC_FLAGS_NONE, GUID_ContainerFormatPng, snorm_png.c_str(), nullptr);
        if (FAILED(hr)) return finish(false, "save_bc5_snorm_png");
        EncodeJob snorm_job;
        snorm_job.input = snorm_png.wstring();
        snorm_job.output = snorm_dds.wstring();
        snorm_job.format = "BC5_SNORM";
        snorm_job.mip_count = 1;
        snorm_job.source_color_policy = "ignore_srgb_metadata";
        if (!encoded_ok(encode_dds_job(snorm_job))) return finish(false, "encode_bc5_snorm");
        PreviewJob snorm_preview;
        snorm_preview.input = snorm_dds.wstring();
        snorm_preview.output = snorm_dec.wstring();
        snorm_preview.max_dimension = 0;
        if (!decoded_ok(decode_preview_job(snorm_preview))) return finish(false, "decode_bc5_snorm");
        DirectX::ScratchImage dec;
        DirectX::TexMetadata dmeta{};
        hr = DirectX::LoadFromWICFile(snorm_dec.c_str(), DirectX::WIC_FLAGS_FORCE_RGB | DirectX::WIC_FLAGS_IGNORE_SRGB, &dmeta, dec);
        const DirectX::Image* dframe = FAILED(hr) ? nullptr : dec.GetImage(0, 0, 0);
        if (!dframe || dframe->pixels[0] > 8 || dframe->pixels[4] < 120 || dframe->pixels[4] > 135 || dframe->pixels[8] < 247) {
            return finish(false, "bc5_snorm_signed_range");
        }
    }

    // Wave 1 H6 + H13 + M21 + L24 checks.
    {
        const fs::path one_png = root / L"one_by_one.png";
        DirectX::ScratchImage one_img;
        if (FAILED(one_img.Initialize2D(DXGI_FORMAT_R8G8B8A8_UNORM, 1, 1, 1, 1))) return finish(false, "init_one_by_one");
        std::memset(one_img.GetPixels(), 200, 4);
        if (FAILED(DirectX::SaveToWICFile(*one_img.GetImage(0, 0, 0), DirectX::WIC_FLAGS_NONE, GUID_ContainerFormatPng, one_png.c_str(), nullptr))) {
            return finish(false, "save_one_by_one");
        }
        EncodeJob one_job;
        one_job.input = one_png.wstring();
        one_job.output = (root / L"one_by_one.dds").wstring();
        one_job.format = "BC7_UNORM";
        one_job.mip_count = 0;
        const std::string one_rep = encode_dds_job(one_job);
        if (!encoded_ok(one_rep) || one_rep.find("\"mip_count\":1") == std::string::npos) {
            return finish(false, "one_by_one_full_mips");
        }
        EncodeJob uint_job = one_job;
        uint_job.output = (root / L"uint.dds").wstring();
        uint_job.format = "R8_UINT";
        if (encoded_ok(encode_dds_job(uint_job))) {
            return finish(false, "uint_format_refused");
        }
        EncodeJob norm_job;
        norm_job.input = source_png.wstring();
        norm_job.output = (root / L"norm_mips.dds").wstring();
        norm_job.format = "BC5_UNORM";
        norm_job.mip_count = 0;
        norm_job.source_color_policy = "ignore_srgb_metadata";
        norm_job.renormalize_normals = true;
        if (!encoded_ok(encode_dds_job(norm_job))) {
            return finish(false, "renormalize_normals");
        }
    }

    return finish(true, "");
}
