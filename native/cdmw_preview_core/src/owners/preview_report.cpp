
static size_t resident_preview_metadata_cache_count() {
    return resident_pathc_cache_count()
        + resident_material_graph_metadata_count()
        + resident_parsed_material_sidecar_cache_count()
        + resident_cross_package_scan_cache_count();
}

static void release_resident_preview_metadata_caches() {
    release_resident_pathc_cache();
    release_resident_material_graph_metadata();
    release_resident_parsed_material_sidecar_cache();
    release_resident_cross_package_scan_cache();
}

// The healthy job-completion path bounds the metadata caches instead of
// releasing them: rebuilding the technique index alone decodes every
// .technique/.material entry of a .pamt and costs about a second per job. The
// error path and the service recycle guards still clear everything outright.
static void trim_resident_preview_metadata_caches() {
    trim_resident_pathc_cache();
    trim_resident_material_graph_metadata();
    trim_resident_parsed_material_sidecar_cache();
    // The scan results stay resident; only the stat-pass memo resets so the
    // next job re-validates the on-disk .pamt set exactly once.
    invalidate_cross_package_scan_signatures();
}

struct PreviewCacheReleaseStats {
    size_t pamt_before = 0;
    size_t pamt_after = 0;
    size_t metadata_before = 0;
    size_t metadata_after = 0;
    size_t archive_lite_lookup_before = 0;
    size_t archive_lite_lookup_after = 0;
};

static PreviewCacheReleaseStats release_preview_job_caches() {
    PreviewCacheReleaseStats stats;
    stats.pamt_before = resident_pamt_index_count();
    stats.metadata_before = resident_preview_metadata_cache_count();
    stats.archive_lite_lookup_before = resident_archive_lite_lookup_count();
    // Trimmed rather than released: keeping recently used indexes and material
    // metadata resident is what stops every job paying to rebuild them. The
    // error path below still clears the caches outright, and the archive-lite
    // lookup is always released because it holds an open handle on its index
    // file, which must stay replaceable between jobs.
    trim_resident_pamt_indexes();
    trim_resident_preview_metadata_caches();
    release_resident_archive_lite_lookup();
    stats.pamt_after = resident_pamt_index_count();
    stats.metadata_after = resident_preview_metadata_cache_count();
    stats.archive_lite_lookup_after = resident_archive_lite_lookup_count();
    return stats;
}

static void append_preview_cache_release_report(
    std::ostringstream& out,
    const PreviewCacheReleaseStats& stats
) {
    out << "\"native_pamt_index_resident_before_release\":" << stats.pamt_before << ","
        << "\"native_pamt_index_resident_after_release\":" << stats.pamt_after << ","
        << "\"native_pamt_index_cache_released\":" << (stats.pamt_after == 0 ? "true" : "false") << ","
        // The job-completion path keeps a bounded recency set of indexes;
        // anything above that means the trim failed to bound the resident set.
        << "\"native_pamt_index_cache_bounded\":" << (stats.pamt_after <= kResidentPamtIndexMaxCount ? "true" : "false") << ","
        << "\"native_metadata_cache_resident_before_release\":" << stats.metadata_before << ","
        << "\"native_metadata_cache_resident_after_release\":" << stats.metadata_after << ","
        << "\"native_metadata_cache_released\":" << (stats.metadata_after == 0 ? "true" : "false") << ",";
    out << "\"archive_lite_lookup_resident_before_release\":" << stats.archive_lite_lookup_before << ","
        << "\"archive_lite_lookup_resident_after_release\":" << stats.archive_lite_lookup_after << ","
        << "\"archive_lite_lookup_released\":" << (stats.archive_lite_lookup_after == 0 ? "true" : "false") << ",";
}

// Per-phase wall times so a slow preview shows where the job spent it without
// re-instrumenting the pipeline.
static void append_native_phase_timing_report(std::ostringstream& out, const NativePackage& package) {
    out << "\"native_pamt_index_ms\":" << package.pamt_index_ms << ","
        << "\"native_mesh_parse_ms\":" << package.mesh_parse_ms << ","
        << "\"native_material_binding_ms\":" << package.material_binding_ms << ","
        << "\"native_material_graph_ms\":" << package.material_graph_ms << ","
        << "\"native_material_sidecar_lookup_ms\":" << package.material_sidecar_lookup_ms << ","
        << "\"native_material_sidecar_parse_ms\":" << package.material_sidecar_parse_ms << ","
        << "\"native_material_declaration_ms\":" << package.material_declaration_ms << ","
        << "\"native_material_texture_ms\":" << package.material_texture_ms << ","
        << "\"native_material_finish_ms\":" << package.material_finish_ms << ","
        << "\"native_material_mesh_reference_ms\":" << package.material_mesh_reference_ms << ","
        << "\"native_package_write_ms\":" << package.package_write_ms << ",";
}

// A same-stem item prefab can name further model components. Merging them is
// the only part of package generation that reaches back into the archive for
// more geometry, and it carries its own reporting rows and notes, so it reads
// as its own step rather than as a branch of the .pac case.
static void merge_prefab_component_meshes(
    const EntryJob& job,
    const PamtIndex& index,
    NativePackage& package,
    NativeMeshParseResult& parsed) {
    int component_models_added = 0;
    int component_batches_added = 0;
    int component_models_available = 0;
    const bool head_components = head_prefab_components_are_required(job);
    const std::vector<ArchiveEntryRef> prefab_components = enabled_prefab_component_refs_for_job(job, index);
    for (const ArchiveEntryRef& component : prefab_components) {
        if (lower_copy(component.path) == lower_copy(job.path)) continue;
        ++component_models_available;
        add_asset_family_row(package, NativeAssetFamilyRow{
            "Prefab / Components",
            "Model Component",
            component.basename.empty() ? basename_from_path(component.path) : component.basename,
            component.path,
            "Resolved",
            "Prefab",
            "authoritative",
            head_components ? "required" : "optional",
            head_components
                ? "Required head component; geometry and materials load with the selected head."
                : "Available prefab model component; geometry and materials load only when enabled in Archive Browser Parts.",
            "model",
            "Prefab model component",
            "",
            "",
            "",
            package_label_for_ref(component),
            component.extension,
            "",
            "",
            "",
            ""
        });
        if (!head_components && !prefab_component_enabled_for_job(component, job)) continue;
        try {
            const std::vector<char> component_data = read_archive_ref_decoded_bytes(component);
            NativeMeshParseResult component_parse;
            if (component.extension == ".pac") {
                component_parse.meshes = parse_pac_submeshes(component_data);
                component_parse.parser = "native_pac_par_sections";
            } else if (component.extension == ".pam") {
                component_parse = parse_pam_submeshes(component_data);
            } else if (component.extension == ".pamlod") {
                component_parse = parse_pamlod_submeshes(component_data);
            } else if (component.extension == ".pat") {
                component_parse = parse_pat_submeshes(component_data);
            }
            if (component_parse.meshes.empty()) continue;
            if (head_components) {
                for (const PreviewContextComponentRef& context : job.preview_context_components) {
                    if (lower_copy(context.entry.path) != lower_copy(component.path)
                        || context.presentation_geometry_path.empty()) continue;
                    const size_t count = apply_presentation_geometry_bytes(
                        read_binary_file(context.presentation_geometry_path), component_parse.meshes);
                    ++package.context_presentation_component_count;
                    package.context_presentation_vertex_count += static_cast<int>(count);
                    break;
                }
            }
            const int component_index = component_models_added + 1;
            const int global_submesh_offset = static_cast<int>(parsed.meshes.size());
            for (size_t mesh_index = 0; mesh_index < component_parse.meshes.size(); ++mesh_index) {
                NativeSubmesh& mesh = component_parse.meshes[mesh_index];
                mesh.source_model_path = component.path;
                mesh.source_component_label = component.basename.empty() ? basename_from_path(component.path) : component.basename;
                mesh.source_component_index = component_index;
                // Required head pieces use ordinary part visibility controls;
                // they must not be unchecked as unloaded optional attachments.
                mesh.source_prefab_component = !head_components;
                if (mesh.source_local_submesh_index < 0) mesh.source_local_submesh_index = mesh.source_submesh_index;
                mesh.source_submesh_index = global_submesh_offset + static_cast<int>(mesh_index);
            }
            component_batches_added += static_cast<int>(component_parse.meshes.size());
            parsed.meshes.insert(
                parsed.meshes.end(),
                std::make_move_iterator(component_parse.meshes.begin()),
                std::make_move_iterator(component_parse.meshes.end()));
            ++component_models_added;
        } catch (const std::exception& exc) {
            package.notes.push_back("native prefab composite component skipped:" + component.path + ":" + exc.what());
        }
    }
    if (component_models_added > 0) {
        parsed.parser += "+prefab_composite";
        package.notes.push_back(
            "native prefab composite: added " + std::to_string(component_models_added) +
            " referenced model component(s), " + std::to_string(component_batches_added) +
            " batch(es), from same-stem item prefab"
        );
    } else if (component_models_available > 0) {
        package.notes.push_back(
            "native prefab composite: " + std::to_string(component_models_available) +
            " referenced model component(s) available; none loaded until enabled in Archive Browser Parts"
        );
    }
}

static int model_property_index_for_path(const EntryJob& job, std::string path) {
    std::replace(path.begin(), path.end(), '\\', '/');
    const auto found = job.model_property_indices.find(lower_copy(path));
    return found == job.model_property_indices.end() ? 0 : found->second;
}

static void merge_preview_context_component_meshes(
    const EntryJob& job,
    NativePackage& package,
    NativeMeshParseResult& parsed) {
    int next_component_index = 1;
    for (const NativeSubmesh& mesh : parsed.meshes) {
        next_component_index = std::max(next_component_index, mesh.source_component_index + 1);
    }
    int component_models_added = 0;
    int component_batches_added = 0;
    for (const PreviewContextComponentRef& context : job.preview_context_components) {
        if (head_prefab_components_are_required(job)
            && std::any_of(parsed.meshes.begin(), parsed.meshes.end(), [&](const NativeSubmesh& mesh) {
                return lower_copy(mesh.source_model_path) == lower_copy(context.entry.path);
            })) continue;
        try {
            const std::vector<char> component_data = read_archive_ref_decoded_bytes(context.entry);
            NativeMeshParseResult component_parse;
            if (context.entry.extension == ".pac") {
                component_parse.meshes = parse_pac_submeshes(component_data);
                component_parse.parser = "native_pac_par_sections";
            } else if (context.entry.extension == ".pam") {
                component_parse = parse_pam_submeshes(component_data);
            } else if (context.entry.extension == ".pamlod") {
                component_parse = parse_pamlod_submeshes(component_data);
            } else {
                throw std::runtime_error("unsupported Character Context model extension");
            }
            if (component_parse.meshes.empty()) {
                throw std::runtime_error("no renderable geometry");
            }
            if (!context.presentation_geometry_path.empty()) {
                const size_t presentation_vertices = apply_presentation_geometry_bytes(
                    read_binary_file(context.presentation_geometry_path),
                    component_parse.meshes);
                ++package.context_presentation_component_count;
                package.context_presentation_vertex_count += static_cast<int>(presentation_vertices);
                package.notes.push_back(
                    "native Character Context presentation geometry applied: "
                    + context.entry.path
                    + (context.presentation_geometry_source.empty()
                        ? std::string()
                        : ": " + context.presentation_geometry_source));
            }
            const int component_index = next_component_index++;
            const int global_submesh_offset = static_cast<int>(parsed.meshes.size());
            const std::string label = context.label.empty()
                ? (context.entry.basename.empty() ? basename_from_path(context.entry.path) : context.entry.basename)
                : context.label;
            for (size_t mesh_index = 0; mesh_index < component_parse.meshes.size(); ++mesh_index) {
                NativeSubmesh& mesh = component_parse.meshes[mesh_index];
                for (Vec3& position : mesh.positions) {
                    position.x *= context.scale;
                    position.y *= context.scale;
                    position.z *= context.scale;
                }
                mesh.source_model_path = context.entry.path;
                mesh.source_component_label = label;
                mesh.source_component_index = component_index;
                mesh.source_prefab_component = true;
                mesh.source_context_component = true;
                if (mesh.source_local_submesh_index < 0) mesh.source_local_submesh_index = mesh.source_submesh_index;
                mesh.source_submesh_index = global_submesh_offset + static_cast<int>(mesh_index);
            }
            component_batches_added += static_cast<int>(component_parse.meshes.size());
            parsed.meshes.insert(
                parsed.meshes.end(),
                std::make_move_iterator(component_parse.meshes.begin()),
                std::make_move_iterator(component_parse.meshes.end()));
            add_asset_family_row(package, NativeAssetFamilyRow{
                "Character Context",
                context.slot,
                label,
                context.entry.path,
                "Loaded",
                context.authority,
                context.authority,
                "preview-only",
                "Read-only Character Context component; excluded from edit, export, and archive mutation authority.",
                "model",
                "Character Context",
                "",
                "",
                "",
                package_label_for_ref(context.entry),
                context.entry.extension,
                "",
                "",
                "",
                ""
            });
            ++component_models_added;
        } catch (const std::exception& exc) {
            package.notes.push_back(
                "native Character Context component skipped:" + context.entry.path + ":" + exc.what());
        }
    }
    if (component_models_added > 0) {
        parsed.parser += "+character_context";
        package.notes.push_back(
            "native Character Context: added " + std::to_string(component_models_added)
            + " preview-only model component(s), " + std::to_string(component_batches_added)
            + " batch(es)");
    }
}

static NativePackage try_generate_native_package(const EntryJob& job, const std::vector<char>& data) {
    NativePackage package;
    NativeMeshParseResult parsed;
    const auto pamt_index_started = std::chrono::steady_clock::now();
    emit_preview_progress("indexing_archives");
    std::optional<PamtIndex> bounded_index;
    const PamtIndex* index = nullptr;
    if (job.archive_dependency_entries_complete) {
        bounded_index.emplace(build_bounded_pamt_index(job));
        index = &*bounded_index;
        package.pamt_index_bounded_snapshot = true;
    } else {
        index = &cached_pamt_index(job.entry.pamt_path, job.cache_root);
    }
    package.pamt_index_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - pamt_index_started).count();
    package.pamt_index_entries = index->entry_count;
    package.pamt_index_cache_hit = index->persistent_cache_hit;
    package.pamt_index_cache_path = path_utf8(index->persistent_cache_path);
    const auto mesh_parse_started = std::chrono::steady_clock::now();
    emit_preview_progress("parsing_model");
    if (job.extension == ".pac") {
        parsed.meshes = parse_pac_submeshes(data);
        parsed.parser = "native_pac_par_sections";
        for (size_t mesh_index = 0; mesh_index < parsed.meshes.size(); ++mesh_index) {
            NativeSubmesh& mesh = parsed.meshes[mesh_index];
            mesh.source_model_path = job.path;
            mesh.source_component_label = job.entry.basename.empty() ? basename_from_path(job.path) : job.entry.basename;
            mesh.source_component_index = 0;
            mesh.source_prefab_component = false;
            if (mesh.source_local_submesh_index < 0) mesh.source_local_submesh_index = mesh.source_submesh_index;
            mesh.source_submesh_index = static_cast<int>(mesh_index);
        }
        apply_presentation_geometry_override(job, parsed.meshes, package);
        merge_prefab_component_meshes(job, *index, package, parsed);
    } else if (job.extension == ".pam") {
        parsed = parse_pam_submeshes(data);
    } else if (job.extension == ".pamlod") {
        parsed = parse_pamlod_submeshes(data);
    } else if (job.extension == ".pat") {
        parsed = parse_pat_submeshes(data);
    } else {
        throw std::runtime_error("native preview-core package generation only supports .pac, .pam, .pamlod, and .pat");
    }
    merge_preview_context_component_meshes(job, package, parsed);
    if (parsed.meshes.empty()) {
        throw std::runtime_error("native model parser found no renderable geometry");
    }
    for (size_t mesh_index = 0; mesh_index < parsed.meshes.size(); ++mesh_index) {
        NativeSubmesh& mesh = parsed.meshes[mesh_index];
        if (mesh.source_model_path.empty()) mesh.source_model_path = job.path;
        mesh.model_property_index = model_property_index_for_path(job, mesh.source_model_path);
        if (mesh.source_component_label.empty()) mesh.source_component_label = job.entry.basename.empty() ? basename_from_path(job.path) : job.entry.basename;
        if (mesh.source_local_submesh_index < 0) mesh.source_local_submesh_index = mesh.source_submesh_index;
        if (mesh.source_submesh_index < 0) mesh.source_submesh_index = static_cast<int>(mesh_index);
    }
    package.mesh_parse = parsed.parser;
    package.lod_count = parsed.lod_count;
    package.mesh_parse_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - mesh_parse_started).count();
    const auto material_binding_started = std::chrono::steady_clock::now();
    std::vector<TextureBinding> bindings;
    if (job.use_textures) {
        emit_preview_progress("resolving_materials");
        bindings = build_material_bindings(job, *index, parsed.meshes, package);
        const auto mesh_reference_started = std::chrono::steady_clock::now();
        append_mesh_reference_bindings(job, *index, parsed.meshes, bindings, package);
        package.material_mesh_reference_ms = std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - mesh_reference_started).count();
    } else {
        package.material_index = "disabled";
        package.material_graph_status = "disabled";
        package.texture_resolution = "disabled";
        package.material_output_quality = "disabled";
        package.material_quality_safe = true;
        package.notes.push_back("native package emitted geometry-only preview because textures were disabled by job settings");
    }
    if (bindings.empty() && job.use_textures) {
        if (package.material_index.empty()) package.material_index = "none";
        package.texture_resolution = "none";
        package.notes.push_back("native package emitted geometry with fallback batch colors because no direct DDS bindings were resolved");
    }
    package.material_binding_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - material_binding_started).count();
    const auto package_write_started = std::chrono::steady_clock::now();
    emit_preview_progress("writing_package");
    NativePackage written = write_d3d11_package(job, parsed.meshes, bindings, package, *index);
    written.package_write_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - package_write_started).count();
    return written;
}

static void reset_preview_dependency_report() {
    reset_archive_lite_lookup_diagnostics();
    reset_preview_decoded_dependencies();
}

static void append_preview_dependency_report(std::ostringstream& out) {
    out << "\"cache_dependency_schema\":1,\"cache_dependency_queries\":[";
    for (size_t i = 0; i < g_archive_lite_dependency_queries.size(); ++i) {
        if (i) out << ",";
        const ArchiveLiteDependencyQuery& query = g_archive_lite_dependency_queries[i];
        out << "{\"basename\":\"" << json_escape(query.basename) << "\","
            << "\"maximum_results\":" << query.max_count << ","
            << "\"scope\":\"" << json_escape(query.scope) << "\"}";
    }
    out << "],\"cache_dependency_entries\":[";
    for (size_t i = 0; i < g_preview_decoded_dependencies.size(); ++i) {
        if (i) out << ",";
        const ArchiveEntryRef& dependency = g_preview_decoded_dependencies[i];
        out << "{\"path\":\"" << json_escape(dependency.path) << "\","
            << "\"pamt_path\":\"" << json_escape(path_utf8(dependency.pamt_path)) << "\","
            << "\"paz_file\":\"" << json_escape(path_utf8(dependency.paz_file)) << "\","
            << "\"offset\":" << dependency.offset << ","
            << "\"comp_size\":" << dependency.comp_size << ","
            << "\"orig_size\":" << dependency.orig_size << ","
            << "\"flags\":" << dependency.flags << ","
            << "\"paz_index\":" << dependency.paz_index << "}";
    }
    out << "],";
}

// The per-job cache figures are all differences against the counters as they
// stood when the job started, so they are captured together rather than as five
// separate locals that have to be kept in step by hand.
struct PreviewCacheCounters {
    std::uint64_t decoded_hits;
    std::uint64_t decoded_misses;
    std::uint64_t decoded_evictions;
    std::uint64_t sidecar_hits;
    std::uint64_t sidecar_misses;
};

static PreviewCacheCounters current_preview_cache_counters() {
    return PreviewCacheCounters{
        decoded_entry_cache_hits(),
        decoded_entry_cache_misses(),
        decoded_entry_cache_evictions(),
        sidecar_parse_cache_hits(),
        sidecar_parse_cache_misses(),
    };
}

static void capture_preview_failure(const std::exception& error, std::string& reason, std::string& fields) {
    const auto* filesystem = dynamic_cast<const fs::filesystem_error*>(&error);
    reason = filesystem ? FileAccessError(filesystem->path1(), filesystem->code(), "access").what() : error.what();
    fields = file_error_fields(error);
}

std::string preview_report_for_job(const fs::path& job_path) {
    const auto started = std::chrono::steady_clock::now();
    reset_preview_dependency_report();
    EntryJob job = parse_job(job_path);
    const PreviewProgressScope progress_scope(job.emit_progress);
    std::string status = "unsupported", fallback_reason, message, format_fourcc, file_failure;
    std::uint64_t bytes_read = 0;
    const int compression_type = static_cast<int>(job.flags & 0x0F);
    bool raw_read_ok = false;
    NativePackage package;
    const PreviewCacheCounters counters_before = current_preview_cache_counters();
    try {
        fs::create_directories(native_file_path(job.output_root));
        fs::create_directories(native_file_path(job.cache_root));
        emit_preview_progress("reading_model");
        auto data = read_entry_decoded_bytes(job);
        bytes_read = static_cast<std::uint64_t>(data.size());
        format_fourcc = fourcc_from_bytes(data);
        raw_read_ok = true;
        if (job.extension != ".pam" && job.extension != ".pamlod" && job.extension != ".pac" && job.extension != ".pat") {
            fallback_reason = "selected entry is not a native-preview-core model target";
        } else if (compression_type != 0 && compression_type != 1 && compression_type != 2 && job.comp_size != job.orig_size) {
            fallback_reason = "native decompression/reconstruction is not enabled for this milestone";
        } else {
            try {
                package = try_generate_native_package(job, data);
                if (package.batch_count > 0 && !package.path.empty()) {
                    status = "ok";
                    fallback_reason.clear();
                    message = "native preview-core generated a D3D11 package";
                } else {
                    fallback_reason = "native preview-core generated no renderable batches";
                }
            } catch (const std::exception& native_exc) {
                capture_preview_failure(native_exc, fallback_reason, file_failure);
            }
        }
        if (message.empty()) {
            message = status == "ok"
                ? "native preview-core generated a D3D11 package"
                : "native preview-core did not generate a D3D11 package";
        }
    } catch (const std::exception& exc) {
        status = "error";
        capture_preview_failure(exc, fallback_reason, file_failure);
        message = "native archive IO preflight failed";
    }
    const PreviewCacheReleaseStats cache_release = release_preview_job_caches();
    const cdmw_native_diag::ProcessMemorySnapshot memory = cdmw_native_diag::current_process_memory();
    const std::string recycle_reason = service_recycle_reason(memory);
    const double elapsed_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - started).count();
    std::ostringstream out;
    out << "{" << file_failure
        << "\"status\":\"" << json_escape(status) << "\","
        << "\"backend\":\"cdmw_preview_core_0.1\","
        << "\"runtime_backend\":\"native_cpp\","
        << "\"package_builder\":\"cdmw_preview_core_cpp\","
        << "\"renderer_contract\":\"d3d11_native_package\","
        << "\"python_fallback_allowed\":false,"
        << "\"native_archive_io\":\"" << (raw_read_ok ? "ok" : "failed") << "\","
        << "\"native_mesh_parser\":\"" << json_escape(package.mesh_parse.empty() ? "pending" : package.mesh_parse) << "\","
        << "\"presentation_geometry_applied\":" << (package.presentation_geometry_applied ? "true" : "false") << ","
        << "\"presentation_geometry_vertex_count\":" << package.presentation_geometry_vertex_count << ","
        << "\"presentation_geometry_source\":\"" << json_escape(package.presentation_geometry_source) << "\","
        << "\"context_presentation_component_count\":" << package.context_presentation_component_count << ","
        << "\"context_presentation_vertex_count\":" << package.context_presentation_vertex_count << ","
        << "\"native_material_index\":\"" << json_escape(package.material_index.empty() ? "pending" : package.material_index) << "\","
        << "\"native_material_graph_status\":\"" << json_escape(package.material_graph_status) << "\","
        << "\"native_material_graph_cache_hit\":" << (package.material_graph_cache_hit ? "true" : "false") << ","
        << "\"native_material_graph_cache_path\":\"" << json_escape(package.material_graph_cache_path) << "\","
        << "\"native_texture_resolution\":\"" << json_escape(package.texture_resolution.empty() ? "pending" : package.texture_resolution) << "\","
        << "\"native_material_output_quality\":\"" << json_escape(package.material_output_quality.empty() ? "pending" : package.material_output_quality) << "\","
        << "\"material_quality_safe\":" << (package.material_quality_safe ? "true" : "false") << ","
        << "\"base_missing_count\":" << package.base_missing_count << ","
        << "\"base_low_res_count\":" << package.base_low_res_count << ","
        << "\"base_low_confidence_count\":" << package.base_low_confidence_count << ","
        << "\"base_technical_count\":" << package.base_technical_count << ","
        << "\"schema_version\":" << std::max(kNativePackageSchemaVersion, job.schema_version) << ","
        << "\"material_semantics_version\":" << kNativeMaterialSemanticsVersion << ","
        << "\"material_graph_version\":" << kNativeMaterialGraphVersion << ","
        << "\"visible_texture_mode\":\"" << json_escape(job.visible_texture_mode) << "\","
        << "\"entry_path\":\"" << json_escape(job.path) << "\","
        << "\"extension\":\"" << json_escape(job.extension) << "\","
        << "\"format_fourcc\":\"" << json_escape(format_fourcc) << "\","
        << "\"compression_type\":" << compression_type << ","
        << "\"bytes_read\":" << bytes_read << ","
        << "\"batch_count\":" << package.batch_count << ","
        << "\"vertex_count\":" << package.vertex_count << ","
        << "\"face_count\":" << package.face_count << ","
        << "\"lod_count\":" << package.lod_count << ","
        << "\"dds_candidates\":" << package.dds_candidates << ","
        << "\"dds_extracted\":" << package.dds_extracted << ","
        << "\"native_pamt_index_entries\":" << package.pamt_index_entries << ","
        << "\"native_pamt_index_bounded_snapshot\":" << (package.pamt_index_bounded_snapshot ? "true" : "false") << ","
        << "\"native_pamt_index_cache_hit\":" << (package.pamt_index_cache_hit ? "true" : "false") << ","
        << "\"native_pamt_index_cache_path\":\"" << json_escape(package.pamt_index_cache_path) << "\",";
    append_native_phase_timing_report(out, package);
    append_preview_cache_release_report(out, cache_release);
    out << "\"asset_family_reference_count\":" << package.asset_family_reference_count << ","
        << "\"archive_lookup_backend\":\"" << json_escape(archive_lite_lookup_backend()) << "\","
        << "\"archive_lookup_queries\":" << g_archive_lite_lookup_queries << ","
        << "\"archive_lookup_candidates\":" << g_archive_lite_lookup_candidates << ","
        << "\"archive_lookup_error\":\"" << json_escape(g_archive_lite_lookup_error) << "\",";
    append_preview_dependency_report(out);
    out << "\"decoded_cache_entries\":" << decoded_entry_cache_entries() << ","
        << "\"decoded_cache_bytes\":" << decoded_entry_cache_bytes() << ","
        << "\"decoded_cache_hits\":" << decoded_entry_cache_hits() << ","
        << "\"decoded_cache_misses\":" << decoded_entry_cache_misses() << ","
        << "\"decoded_cache_evictions\":" << decoded_entry_cache_evictions() << ","
        << "\"decoded_cache_job_hits\":" << (decoded_entry_cache_hits() - counters_before.decoded_hits) << ","
        << "\"decoded_cache_job_misses\":" << (decoded_entry_cache_misses() - counters_before.decoded_misses) << ","
        << "\"decoded_cache_job_evictions\":" << (decoded_entry_cache_evictions() - counters_before.decoded_evictions) << ","
        << "\"sidecar_parse_cache_hits\":" << sidecar_parse_cache_hits() << ","
        << "\"sidecar_parse_cache_misses\":" << sidecar_parse_cache_misses() << ","
        << "\"sidecar_parse_cache_job_hits\":" << (sidecar_parse_cache_hits() - counters_before.sidecar_hits) << ","
        << "\"sidecar_parse_cache_job_misses\":" << (sidecar_parse_cache_misses() - counters_before.sidecar_misses) << ","
        << "\"process_working_set_bytes\":" << (memory.ok ? memory.working_set_bytes : 0ull) << ","
        << "\"process_private_bytes\":" << (memory.ok ? memory.private_bytes : 0ull) << ","
        << "\"service_job_count\":" << g_service_job_count << ","
        << "\"service_recycle_reason\":\"" << json_escape(recycle_reason) << "\","
        << "\"elapsed_ms\":" << elapsed_ms << ","
        << "\"package_path\":\"" << json_escape(status == "ok" ? path_utf8(package.path) : "") << "\","
        << "\"fallback_reason\":\"" << json_escape(fallback_reason) << "\","
        << "\"message\":\"" << json_escape(message) << "\","
        << "\"base_quality_notes\":[";
    for (size_t i = 0; i < package.base_quality_notes.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(package.base_quality_notes[i]) << "\"";
    }
    out << "],"
        << "\"selected_texture_examples\":[";
    for (size_t i = 0; i < package.selected_texture_examples.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(package.selected_texture_examples[i]) << "\"";
    }
    out << "],"
        << "\"rejected_texture_examples\":[";
    for (size_t i = 0; i < package.rejected_texture_examples.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(package.rejected_texture_examples[i]) << "\"";
    }
    out << "],"
        << "\"notes\":[";
    for (size_t i = 0; i < package.notes.size(); ++i) {
        if (i) out << ",";
        out << "\"" << json_escape(package.notes[i]) << "\"";
    }
    out << "]"
        << "}";
    return out.str();
}

struct CommonArgs {
    fs::path crash_dir;
    fs::path diagnostic_log;
};

CommonArgs parse_common_args(int argc, char** argv) {
    CommonArgs args;
    for (int i = 1; i < argc; ++i) {
        std::string key = argv[i] ? argv[i] : "";
        auto next = [&]() -> fs::path {
            if (i + 1 >= argc) return {};
            return utf8_path(argv[++i]);
        };
        if (key == "--crash-dir") args.crash_dir = next();
        else if (key == "--diagnostic-log") args.diagnostic_log = next();
    }
    return args;
}

int run_preview_job(const fs::path& job_path, const fs::path& report_path) {
    try {
        cdmw_native_diag::event(
            "preview_job_start",
            {
                {"job_path", cdmw_native_diag::path_to_utf8(job_path)},
                {"report_path", cdmw_native_diag::path_to_utf8(report_path)},
                {"service_job_count", std::to_string(g_service_job_count)}
            });
        write_text(report_path, preview_report_for_job(job_path));
        const cdmw_native_diag::ProcessMemorySnapshot memory = cdmw_native_diag::current_process_memory();
        cdmw_native_diag::event(
            "preview_job_complete",
            {
                {"job_path", cdmw_native_diag::path_to_utf8(job_path)},
                {"report_path", cdmw_native_diag::path_to_utf8(report_path)},
                {"decoded_cache_entries", std::to_string(decoded_entry_cache_entries())},
                {"decoded_cache_bytes", std::to_string(decoded_entry_cache_bytes())},
                {"decoded_cache_hits", std::to_string(decoded_entry_cache_hits())},
                {"decoded_cache_misses", std::to_string(decoded_entry_cache_misses())},
                {"decoded_cache_evictions", std::to_string(decoded_entry_cache_evictions())},
                {"service_job_count", std::to_string(g_service_job_count)},
                {"service_recycle_reason", service_recycle_reason(memory)}
            });
        return 0;
    } catch (const std::exception& exc) {
        release_resident_pamt_indexes();
        release_resident_preview_metadata_caches();
        std::ostringstream out;
        out << "{" << file_error_fields(exc) << "\"status\":\"error\",\"backend\":\"cdmw_preview_core_0.1\",\"message\":\""
            << json_escape(exc.what()) << "\",\"fallback_reason\":\"" << json_escape(exc.what()) << "\"}";
        try {
            write_text(report_path, out.str());
        } catch (...) {
        }
        std::cerr << exc.what() << "\n";
        cdmw_native_diag::event("preview_job_error", {{"job_path", cdmw_native_diag::path_to_utf8(job_path)}, {"message", exc.what()}});
        return 2;
    }
}

int run_mesh_audit_job(const fs::path& input_path, const fs::path& report_path, const std::string& filename) {
    try {
        std::vector<char> data = read_binary_file(input_path);
        const std::string lowered = lower_copy(filename);
        std::string format = "pam";
        NativeMeshParseResult parsed;
        if (lowered.ends_with(".pac")) {
            format = "pac";
            parsed.meshes = parse_pac_submeshes(data);
            parsed.parser = "native_pac";
        } else if (lowered.ends_with(".pamlod")) {
            format = "pamlod";
            parsed = parse_pamlod_submeshes(data);
        } else if (lowered.ends_with(".pat")) {
            format = "pat";
            parsed = parse_pat_submeshes(data);
        } else {
            parsed = parse_pam_submeshes(data);
        }
        std::uint64_t vertex_count = 0;
        std::uint64_t index_count = 0;
        int safe_mesh_count = 0;
        for (const NativeSubmesh& mesh : parsed.meshes) {
            vertex_count += static_cast<std::uint64_t>(mesh.positions.size());
            index_count += static_cast<std::uint64_t>(mesh.indices.size());
            if (mesh.geometry_safe) ++safe_mesh_count;
        }
        std::ostringstream out;
        out << "{\"status\":\"ok\","
            << "\"backend\":\"cdmw_preview_core_mesh_audit_0.1\","
            << "\"parser\":\"" << json_escape(parsed.parser) << "\","
            << "\"format\":\"" << json_escape(format) << "\","
            << "\"layout\":\"" << json_escape(parsed.parser) << "\","
            << "\"filename\":\"" << json_escape(filename) << "\","
            << "\"submesh_count\":" << parsed.meshes.size() << ","
            << "\"safe_submesh_count\":" << safe_mesh_count << ","
            << "\"vertex_count\":" << vertex_count << ","
            << "\"index_count\":" << index_count << ","
            << "\"face_count\":" << (index_count / 3u) << ","
            << "\"lod_count\":" << parsed.lod_count << ","
            << "\"supported\":true,"
            << "\"rebuild_supported\":false,"
            << "\"parity_ready\":false,"
            << "\"bytes_written\":0,"
            << "\"fallback_reason\":\"native mesh rebuild parity is not enabled for this layout\","
            << "\"rebuild_enabled\":false}";
        write_text(report_path, out.str());
        return 0;
    } catch (const std::exception& exc) {
        std::ostringstream out;
        out << "{" << file_error_fields(exc) << "\"status\":\"error\","
            << "\"supported\":false,"
            << "\"backend\":\"cdmw_preview_core_mesh_audit_0.1\","
            << "\"message\":\"" << json_escape(exc.what()) << "\","
            << "\"format\":\"unknown\","
            << "\"layout\":\"unknown\","
            << "\"rebuild_supported\":false,"
            << "\"parity_ready\":false,"
            << "\"bytes_written\":0,"
            << "\"fallback_reason\":\"" << json_escape(exc.what()) << "\","
            << "\"rebuild_enabled\":false}";
        try {
            write_text(report_path, out.str());
        } catch (...) {
        }
        std::cerr << exc.what() << "\n";
        return 2;
    }
}

int run_mesh_parse_job(const fs::path& input_path, const fs::path& report_path, const std::string& filename) {
    return run_mesh_audit_job(input_path, report_path, filename);
}
