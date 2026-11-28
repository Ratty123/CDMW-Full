#include "texture_tool_internal.h"

#include <wincodec.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cctype>
#include <cstdint>
#include <cstring>
#include <exception>
#include <filesystem>
#include <iostream>
#include <sstream>
#include <string>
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

std::string preview_error(const PreviewJob& job, const std::string& message) {
    return "{\"status\":\"error\",\"backend\":\"directxtex_native_0.2\",\"source_path\":\"" +
        json_escape(wide_to_utf8(job.input)) + "\",\"output_path\":\"" +
        json_escape(wide_to_utf8(job.output)) + "\",\"message\":\"" + json_escape(message) + "\"}";
}

std::string hresult_message(const char* operation, HRESULT hr) {
    std::ostringstream out;
    out << operation << " failed: 0x" << std::hex << static_cast<unsigned int>(hr);
    return out.str();
}

bool should_invert_green(const PreviewJob& job) {
    const std::string slot = lower_copy(job.slot);
    const std::string normal_space = lower_copy(job.normal_space);
    return lower_copy(job.output_pixel_type) == "rgba8" &&
        slot == "normal" &&
        (normal_space == "green_up" || normal_space == "auto");
}

void invert_green_channel(DirectX::ScratchImage& image) {
    const DirectX::Image* frame = image.GetImage(0, 0, 0);
    if (!frame || frame->format != DXGI_FORMAT_R8G8B8A8_UNORM) return;
    for (size_t y = 0; y < frame->height; ++y) {
        uint8_t* row = frame->pixels + (frame->rowPitch * y);
        for (size_t x = 0; x < frame->width; ++x) {
            uint8_t* pixel = row + (x * 4);
            pixel[1] = static_cast<uint8_t>(255 - pixel[1]);
        }
    }
}

bool wants_raw_rgba8(const PreviewJob& job) {
    return lower_copy(job.output_container) == "rgba8_raw";
}

// "CDMWRGBA", then little-endian u32 version, width, height, bytes per pixel and a
// u64 payload size: 32 bytes, followed by the rows top to bottom without padding.
// The caller reads the file once and deletes it, so it is marked temporary: Windows
// then keeps it in memory where it can, and a 256 MB texture does not wait for a disk.
bool write_rgba8_raw(const DirectX::Image& image, const std::wstring& path) {
    const HANDLE file = CreateFileW(
        path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS,
        FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    const auto write_all = [file](const uint8_t* data, uint64_t size) {
        while (size > 0) {
            const DWORD chunk = static_cast<DWORD>(std::min<uint64_t>(size, 64u * 1024u * 1024u));
            DWORD written = 0;
            if (!WriteFile(file, data, chunk, &written, nullptr) || written == 0) return false;
            data += written;
            size -= written;
        }
        return true;
    };
    const uint64_t row_bytes = static_cast<uint64_t>(image.width) * 4;
    const uint64_t payload_bytes = row_bytes * static_cast<uint64_t>(image.height);
    const uint32_t fields[4] = {
        1u, static_cast<uint32_t>(image.width), static_cast<uint32_t>(image.height), 4u,
    };
    uint8_t header[32];
    std::memcpy(header, "CDMWRGBA", 8);
    std::memcpy(header + 8, fields, sizeof(fields));
    std::memcpy(header + 24, &payload_bytes, sizeof(payload_bytes));
    bool ok = write_all(header, sizeof(header));
    if (ok && image.rowPitch == row_bytes) {
        ok = write_all(image.pixels, payload_bytes);
    } else {
        for (size_t y = 0; ok && y < image.height; ++y) {
            ok = write_all(image.pixels + image.rowPitch * y, row_bytes);
        }
    }
    return CloseHandle(file) != 0 && ok;
}

}  // namespace

static std::string preview_result_json(const PreviewJob& job, const DirectX::TexMetadata& metadata, size_t target_width, size_t target_height, const std::string& output_pixel_type, const std::string& srgb_mode, double elapsed) {
    const bool bc_compressed = is_bc_compressed_format(metadata.format);
    const bool normal_green_inverted = should_invert_green(job);
    std::ostringstream out;
    out << "{"
        << "\"status\":\"decoded\","
        << "\"protocol_version\":2,"
        << "\"backend\":\"directxtex_native_0.2\","
        << "\"native_backend\":\"directxtex\","
        << "\"source_path\":\"" << json_escape(wide_to_utf8(job.input)) << "\","
        << "\"output_path\":\"" << json_escape(wide_to_utf8(job.output)) << "\","
        << "\"slot\":\"" << json_escape(job.slot) << "\","
        << "\"srgb_policy\":\"" << json_escape(srgb_mode) << "\","
        << "\"format\":\"" << dxgi_format_name(metadata.format) << "\","
        << "\"dxgi_format\":" << static_cast<unsigned int>(metadata.format) << ","
        << "\"compressed\":" << (bc_compressed ? "true" : "false") << ","
        << "\"compressed_family\":\"" << json_escape(bc_family(metadata.format)) << "\","
        << "\"srgb\":" << (is_srgb_format(metadata.format) ? "true" : "false") << ","
        << "\"direct_upload_candidate\":" << (bc_compressed ? "true" : "false") << ","
        << "\"width\":" << metadata.width << ","
        << "\"height\":" << metadata.height << ","
        << "\"prepared_width\":" << target_width << ","
        << "\"prepared_height\":" << target_height << ","
        << "\"mip_count\":" << metadata.mipLevels << ","
        << "\"requested_mip\":" << job.requested_mip << ","
        << "\"output_pixel_type\":\"" << json_escape(output_pixel_type) << "\","
        << "\"output_container\":\"" << (wants_raw_rgba8(job) ? "rgba8_raw" : "png") << "\","
        << "\"dds_alpha_mode\":\"" << alpha_mode_name(metadata.GetAlphaMode()) << "\","
        << "\"normal_space\":\""
        << (normal_green_inverted ? "green_up_inverted" : json_escape(job.normal_space)) << "\","
        << "\"normal_green_inverted\":" << (normal_green_inverted ? "true" : "false") << ","
        << "\"decode_ms\":" << elapsed
        << "}";
    return out.str();
}

std::string decode_preview_job(const PreviewJob& job) {
    const auto started = std::chrono::steady_clock::now();
    const std::string output_pixel_type = lower_copy(job.output_pixel_type);
    const std::string srgb_mode = lower_copy(job.srgb.empty() ? "auto" : job.srgb);
    if (srgb_mode != "auto" && srgb_mode != "srgb" && srgb_mode != "linear" && srgb_mode != "off") {
        return preview_error(job, "unsupported srgb policy " + job.srgb);
    }
    const bool raw_rgba8 = wants_raw_rgba8(job);
    if ((output_pixel_type != "rgba8" && output_pixel_type != "gray16")
        || (raw_rgba8 && output_pixel_type != "rgba8")) {
        return preview_error(job, "unsupported output_pixel_type " + job.output_pixel_type);
    }

    DirectX::ScratchImage source_image;
    DirectX::TexMetadata metadata{};
    HRESULT hr = DirectX::LoadFromDDSFile(win32_file_path(job.input).c_str(), DirectX::DDS_FLAGS_NONE, &metadata, source_image);
    if (FAILED(hr)) {
        return preview_error(job, hresult_message("LoadFromDDSFile", hr));
    }
    if (metadata.dimension != DirectX::TEX_DIMENSION_TEXTURE2D || metadata.arraySize == 0) {
        return preview_error(job, "DDS is not a supported 2D texture");
    }
    if (job.requested_mip < 0 || static_cast<size_t>(job.requested_mip) >= metadata.mipLevels) {
        return preview_error(
            job,
            "requested mip " + std::to_string(job.requested_mip) +
                " is outside the available range 0.." + std::to_string(metadata.mipLevels - 1)
        );
    }

    const DirectX::Image* selected = source_image.GetImage(static_cast<size_t>(job.requested_mip), 0, 0);
    if (!selected) {
        return preview_error(job, "DDS selected mip image is empty");
    }

    const DXGI_FORMAT output_format = output_pixel_type == "gray16"
        ? DXGI_FORMAT_R16_UNORM
        : DXGI_FORMAT_R8G8B8A8_UNORM;
    DirectX::ScratchImage converted;
    DirectX::Image linear_view = *selected;
    if (output_format == DXGI_FORMAT_R8G8B8A8_UNORM && DirectX::IsSRGB(linear_view.format)) {
        // Reinterpret sRGB formats (compressed BC*_UNORM_SRGB and uncompressed *_UNORM_SRGB)
        // as linear UNORM before Decompress/Convert so DirectXTex does not apply sRGB->linear
        // gamma conversion (~2.2 darkening) on preview decode.
        linear_view.format = DirectX::MakeLinear(linear_view.format);
    }
    const DirectX::Image* convert_source = &linear_view;
    if (output_format == DXGI_FORMAT_R8G8B8A8_UNORM &&
        (linear_view.format == DXGI_FORMAT_BC4_SNORM || linear_view.format == DXGI_FORMAT_BC5_SNORM)) {
        DirectX::ScratchImage float_img;
        hr = DirectX::Decompress(linear_view, DXGI_FORMAT_R16G16B16A16_FLOAT, float_img);
        if (FAILED(hr)) {
            return preview_error(job, hresult_message("Decompress SNORM", hr));
        }
        const DirectX::Image* fframe = float_img.GetImage(0, 0, 0);
        if (!fframe) {
            return preview_error(job, "SNORM float image is empty");
        }
        hr = converted.Initialize2D(output_format, fframe->width, fframe->height, 1, 1);
        if (FAILED(hr)) {
            return preview_error(job, hresult_message("Initialize SNORM RGBA8", hr));
        }
        const DirectX::Image* out_frame = converted.GetImage(0, 0, 0);
        const bool is_bc4 = linear_view.format == DXGI_FORMAT_BC4_SNORM;
        for (size_t y = 0; y < fframe->height; ++y) {
            const uint16_t* src_row = reinterpret_cast<const uint16_t*>(fframe->pixels + y * fframe->rowPitch);
            uint8_t* dst_row = out_frame->pixels + y * out_frame->rowPitch;
            for (size_t x = 0; x < fframe->width; ++x) {
                const uint16_t* src_px = src_row + x * 4;
                // Convert IEEE 754 binary16 to float32
                auto f16_to_f32 = [](uint16_t h) -> float {
                    const uint32_t sign = static_cast<uint32_t>(h & 0x8000u) << 16;
                    const uint32_t exp = (h >> 10) & 0x1Fu;
                    const uint32_t mant = h & 0x03FFu;
                    uint32_t f;
                    if (exp == 0) {
                        if (mant == 0) f = sign;
                        else {
                            uint32_t m = mant;
                            uint32_t e = 127 - 15 + 1;
                            while ((m & 0x0400u) == 0) { m <<= 1; --e; }
                            f = sign | (e << 23) | ((m & 0x03FFu) << 13);
                        }
                    } else if (exp == 31) {
                        f = sign | 0x7F800000u | (mant << 13);
                    } else {
                        f = sign | ((exp + (127 - 15)) << 23) | (mant << 13);
                    }
                    float out_val;
                    std::memcpy(&out_val, &f, sizeof(out_val));
                    return out_val;
                };
                const auto to_u8 = [](float snorm) -> uint8_t {
                    const float unit = std::clamp(snorm * 0.5f + 0.5f, 0.0f, 1.0f);
                    return static_cast<uint8_t>(std::clamp(std::lround(unit * 255.0f), 0L, 255L));
                };
                const uint8_t r = to_u8(f16_to_f32(src_px[0]));
                if (is_bc4) {
                    dst_row[x * 4 + 0] = r;
                    dst_row[x * 4 + 1] = r;
                    dst_row[x * 4 + 2] = r;
                    dst_row[x * 4 + 3] = 255;
                } else {
                    dst_row[x * 4 + 0] = r;
                    dst_row[x * 4 + 1] = to_u8(f16_to_f32(src_px[1]));
                    dst_row[x * 4 + 2] = 0;
                    dst_row[x * 4 + 3] = 255;
                }
            }
        }
        convert_source = out_frame;
    } else if (DirectX::IsCompressed(linear_view.format)) {
        hr = DirectX::Decompress(linear_view, output_format, converted);
        if (FAILED(hr)) {
            return preview_error(job, hresult_message("Decompress", hr));
        }
        convert_source = converted.GetImage(0, 0, 0);
    } else if (linear_view.format != output_format) {
        hr = DirectX::Convert(
            linear_view,
            output_format,
            DirectX::TEX_FILTER_DEFAULT,
            DirectX::TEX_THRESHOLD_DEFAULT,
            converted
        );
        if (FAILED(hr)) {
            return preview_error(job, hresult_message("Convert", hr));
        }
        convert_source = converted.GetImage(0, 0, 0);
    } else {
        hr = converted.InitializeFromImage(linear_view);
        if (FAILED(hr)) {
            return preview_error(job, hresult_message("Initialize decoded image", hr));
        }
        convert_source = converted.GetImage(0, 0, 0);
    }
    if (!convert_source) {
        return preview_error(job, "DDS conversion source is empty");
    }

    DirectX::ScratchImage prepared;
    hr = prepared.InitializeFromImage(*convert_source);
    if (FAILED(hr)) {
        return preview_error(job, hresult_message("Initialize output image", hr));
    }

    const bool treat_as_srgb = (srgb_mode == "srgb") || (srgb_mode == "auto" && is_srgb_format(metadata.format));
    DirectX::ScratchImage resized;
    const DirectX::Image* prepared_image = prepared.GetImage(0, 0, 0);
    size_t target_width = prepared_image ? prepared_image->width : 0;
    size_t target_height = prepared_image ? prepared_image->height : 0;
    DirectX::ScratchImage* output_image = &prepared;
    if (prepared_image && job.max_dimension > 0) {
        const size_t longest = std::max(prepared_image->width, prepared_image->height);
        if (longest > static_cast<size_t>(job.max_dimension)) {
            const double scale = static_cast<double>(job.max_dimension) / static_cast<double>(longest);
            target_width = std::max<size_t>(
                1,
                static_cast<size_t>(std::llround(prepared_image->width * scale))
            );
            target_height = std::max<size_t>(
                1,
                static_cast<size_t>(std::llround(prepared_image->height * scale))
            );
            if (output_format == DXGI_FORMAT_R8G8B8A8_UNORM && treat_as_srgb) {
                prepared.OverrideFormat(DXGI_FORMAT_R8G8B8A8_UNORM_SRGB);
            }
            hr = DirectX::Resize(
                *prepared.GetImage(0, 0, 0),
                target_width,
                target_height,
                DirectX::TEX_FILTER_DEFAULT,
                resized
            );
            if (output_format == DXGI_FORMAT_R8G8B8A8_UNORM && treat_as_srgb) {
                prepared.OverrideFormat(DXGI_FORMAT_R8G8B8A8_UNORM);
                if (SUCCEEDED(hr)) {
                    resized.OverrideFormat(DXGI_FORMAT_R8G8B8A8_UNORM);
                }
            }
            if (FAILED(hr)) {
                return preview_error(job, hresult_message("Resize", hr));
            }
            output_image = &resized;
        }
    }
    if (should_invert_green(job)) {
        invert_green_channel(*output_image);
    }

    std::error_code ec;
    const auto output_path = win32_file_path(job.output);
    fs::create_directories(fs::path(output_path).parent_path(), ec);
    const DirectX::Image* final_image = output_image->GetImage(0, 0, 0);
    if (!final_image) {
        return preview_error(job, "prepared output image is empty");
    }
    if (raw_rgba8) {
        // The pixels the PNG would hold, without the deflate here and the inflate there.
        hr = final_image->format == DXGI_FORMAT_R8G8B8A8_UNORM
                && write_rgba8_raw(*final_image, output_path)
            ? S_OK : E_FAIL;
    } else {
        const GUID* target_wic_format = output_pixel_type == "gray16"
            ? &GUID_WICPixelFormat16bppGray
            : nullptr;
        const DirectX::WIC_FLAGS save_flags = (output_pixel_type == "rgba8" && treat_as_srgb)
            ? DirectX::WIC_FLAGS_FORCE_SRGB
            : DirectX::WIC_FLAGS_NONE;
        hr = DirectX::SaveToWICFile(
            *final_image,
            save_flags,
            GUID_ContainerFormatPng,
            output_path.c_str(),
            target_wic_format
        );
    }
    const auto elapsed = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - started
    ).count();
    if (FAILED(hr)) {
        return preview_error(job, hresult_message(raw_rgba8 ? "Write RGBA8 output" : "SaveToWICFile", hr));
    }

    return preview_result_json(job, metadata, target_width, target_height, output_pixel_type, srgb_mode, elapsed);
}

static std::string decode_preview_guarded(const PreviewJob& job) {
    try {
        return decode_preview_job(job);
    } catch (const std::exception& exc) {
        record_caught_exception("batch_preview_item_exception", "decode_preview", exc.what());
        return exception_item_json(job.input, job.output, "decode_preview", exc.what());
    } catch (...) {
        record_caught_exception("batch_preview_item_exception", "decode_preview", "unknown native exception");
        return exception_item_json(job.input, job.output, "decode_preview", "unknown native exception");
    }
}

int inspect_json(const std::wstring& source) {
    cdmw_native_diag::event("inspect_start", {{"source_path", wide_to_utf8(source)}});
    DirectX::ScratchImage image;
    DirectX::TexMetadata metadata{};
    const HRESULT hr = DirectX::LoadFromDDSFile(win32_file_path(source).c_str(), DirectX::DDS_FLAGS_NONE, &metadata, image);
    if (FAILED(hr)) {
        cdmw_native_diag::event(
            "inspect_error",
            {
                {"source_path", wide_to_utf8(source)},
                {"hresult", std::to_string(static_cast<unsigned int>(hr))},
            }
        );
        std::cout << "{\"status\":\"error\",\"backend\":\"directxtex_native_0.2\",\"source_path\":\""
            << json_escape(wide_to_utf8(source)) << "\",\"message\":\"LoadFromDDSFile failed\"}\n";
        return 2;
    }
    cdmw_native_diag::event(
        "inspect_ok",
        {
            {"source_path", wide_to_utf8(source)},
            {"format", dxgi_format_name(metadata.format)},
            {"width", std::to_string(metadata.width)},
            {"height", std::to_string(metadata.height)},
        }
    );
    std::cout << metadata_json(fs::path(source), metadata, "inspected") << "\n";
    return 0;
}

static int batch_preview_json(const fs::path& job_file, const fs::path& report_file) {
    const std::vector<PreviewJob> jobs = parse_jobs(read_text_file(job_file));
    cdmw_native_diag::event(
        "batch_preview_start",
        {
            {"job_file", cdmw_native_diag::path_to_utf8(job_file)},
            {"report_file", cdmw_native_diag::path_to_utf8(report_file)},
            {"batch_size", std::to_string(jobs.size())},
        }
    );
    std::ostringstream report;
    report << "{\"status\":\"ok\",\"protocol_version\":2,\"backend\":\"directxtex_native_0.2\","
        << "\"batch_size\":" << jobs.size() << ",\"items\":[";
    size_t errors = 0;
    for (size_t index = 0; index < jobs.size(); ++index) {
        if (index) report << ",";
        const std::string item = decode_preview_guarded(jobs[index]);
        if (item.find("\"status\":\"error\"") != std::string::npos) ++errors;
        report << item;
    }
    report << "]}";
    if (!write_text_file(report_file, report.str())) {
        std::cerr << "failed to write report: " << report_file << "\n";
        cdmw_native_diag::event(
            "batch_preview_error",
            {{"reason", "failed to write report"}, {"report_file", cdmw_native_diag::path_to_utf8(report_file)}}
        );
        return 3;
    }
    cdmw_native_diag::event(
        "batch_preview_complete",
        {{"batch_size", std::to_string(jobs.size())}, {"errors", std::to_string(errors)}}
    );
    std::cout << report.str() << "\n";
    return errors ? 2 : 0;
}

int batch_preview_json_guarded(const fs::path& job_file, const fs::path& report_file) {
    try {
        return batch_preview_json(job_file, report_file);
    } catch (const std::exception& exc) {
        record_caught_exception("batch_preview_exception", "batch_preview_json", exc.what());
        return write_batch_exception_report(report_file, "batch_preview_json", exc.what());
    } catch (...) {
        record_caught_exception("batch_preview_exception", "batch_preview_json", "unknown native exception");
        return write_batch_exception_report(report_file, "batch_preview_json", "unknown native exception");
    }
}
