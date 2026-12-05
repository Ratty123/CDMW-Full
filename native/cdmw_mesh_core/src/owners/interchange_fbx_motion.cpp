namespace {

struct FbxVec3 {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
};

FbxVec3 fbx_cross(FbxVec3 a, FbxVec3 b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

double fbx_dot(FbxVec3 a, FbxVec3 b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

FbxVec3 fbx_norm(FbxVec3 v, FbxVec3 fallback) {
    const double len = std::sqrt(fbx_dot(v, v));
    if (!std::isfinite(len) || len <= 1e-10) {
        return fallback;
    }
    return {v.x / len, v.y / len, v.z / len};
}

std::array<float, 7> fbx_pack_world_pose(const ufbx_matrix& m) {
    FbxVec3 x = fbx_norm({m.cols[0].x, m.cols[0].y, m.cols[0].z}, {1.0, 0.0, 0.0});
    const FbxVec3 ry{m.cols[1].x, m.cols[1].y, m.cols[1].z};
    FbxVec3 z_raw = fbx_cross(x, ry);
    if (fbx_dot(z_raw, z_raw) <= 1e-12) {
        const FbxVec3 ortho = std::abs(x.y) < 0.8 ? FbxVec3{0.0, 1.0, 0.0} : FbxVec3{0.0, 0.0, 1.0};
        z_raw = fbx_cross(x, ortho);
    }
    const FbxVec3 z = fbx_norm(z_raw, {0.0, 0.0, 1.0});
    const FbxVec3 y = fbx_norm(fbx_cross(z, x), {0.0, 1.0, 0.0});

    const double m00 = x.x, m01 = y.x, m02 = z.x;
    const double m10 = x.y, m11 = y.y, m12 = z.y;
    const double m20 = x.z, m21 = y.z, m22 = z.z;

    double qx = 0.0, qy = 0.0, qz = 0.0, qw = 1.0;
    const double trace = m00 + m11 + m22;
    if (trace > 0.0) {
        const double s = std::sqrt(trace + 1.0) * 2.0;
        qx = (m21 - m12) / s;
        qy = (m02 - m20) / s;
        qz = (m10 - m01) / s;
        qw = 0.25 * s;
    } else if (m00 > m11 && m00 > m22) {
        const double s = std::sqrt(1.0 + m00 - m11 - m22) * 2.0;
        qx = 0.25 * s;
        qy = (m01 + m10) / s;
        qz = (m02 + m20) / s;
        qw = (m21 - m12) / s;
    } else if (m11 > m22) {
        const double s = std::sqrt(1.0 + m11 - m00 - m22) * 2.0;
        qx = (m01 + m10) / s;
        qy = 0.25 * s;
        qz = (m12 + m21) / s;
        qw = (m02 - m20) / s;
    } else {
        const double s = std::sqrt(1.0 + m22 - m00 - m11) * 2.0;
        qx = (m02 + m20) / s;
        qy = (m12 + m21) / s;
        qz = 0.25 * s;
        qw = (m10 - m01) / s;
    }

    const double qlen = std::sqrt(qx * qx + qy * qy + qz * qz + qw * qw);
    if (qlen > 1e-12 && std::isfinite(qlen)) {
        qx /= qlen;
        qy /= qlen;
        qz /= qlen;
        qw /= qlen;
    } else {
        qx = 0.0;
        qy = 0.0;
        qz = 0.0;
        qw = 1.0;
    }

    const float px = std::isfinite(m.cols[3].x) ? static_cast<float>(m.cols[3].x) : 0.0f;
    const float py = std::isfinite(m.cols[3].y) ? static_cast<float>(m.cols[3].y) : 0.0f;
    const float pz = std::isfinite(m.cols[3].z) ? static_cast<float>(m.cols[3].z) : 0.0f;
    return {
        px,
        py,
        pz,
        static_cast<float>(qx),
        static_cast<float>(qy),
        static_cast<float>(qz),
        static_cast<float>(qw),
    };
}

std::vector<std::size_t> fbx_topological_nodes(const ufbx_scene* scene) {
    const std::size_t count = scene->nodes.count;
    std::vector<std::size_t> ordered;
    ordered.reserve(count);
    std::vector<unsigned char> marks(count, 0);

    std::function<void(std::size_t, unsigned)> visit = [&](std::size_t idx, unsigned depth) {
        if (depth > 256 || marks[idx] == 1) {
            throw std::runtime_error("FBX hierarchy contains a cycle or exceeds depth limit");
        }
        if (marks[idx] == 2) {
            return;
        }
        marks[idx] = 1;
        const ufbx_node* node = scene->nodes.data[idx];
        if (node->parent != nullptr && node->parent->typed_id < count) {
            visit(node->parent->typed_id, depth + 1);
        }
        marks[idx] = 2;
        ordered.push_back(idx);
    };

    for (std::size_t i = 0; i < count; ++i) {
        visit(i, 0);
    }
    return ordered;
}

std::vector<std::size_t> fbx_animated_node_ids(const ufbx_anim_stack* stack, std::size_t node_count) {
    std::vector<bool> seen(node_count, false);
    std::vector<std::size_t> ids;
    for (std::size_t li = 0; li < stack->layers.count; ++li) {
        const ufbx_anim_layer* layer = stack->layers.data[li];
        for (std::size_t pi = 0; pi < layer->anim_props.count; ++pi) {
            const ufbx_anim_prop& prop = layer->anim_props.data[pi];
            if (prop.element != nullptr && prop.element->type == UFBX_ELEMENT_NODE) {
                const std::size_t tid = prop.element->typed_id;
                if (tid < node_count && !seen[tid]) {
                    seen[tid] = true;
                    ids.push_back(tid);
                }
            }
        }
    }
    std::sort(ids.begin(), ids.end());
    return ids;
}

}  // namespace

std::string fbx_motion_report_json(const JsonValue& root) {
    const std::string fbx_path = string_or(root.get("fbx_path"), "");
    if (fbx_path.empty()) {
        throw std::runtime_error("missing fbx_path");
    }
    const std::string mode = string_or(root.get("mode"), "inspect");
    if (mode != "inspect" && mode != "sample") {
        throw std::runtime_error("unsupported fbx_motion mode: " + mode);
    }

    constexpr std::size_t kMaxFbxBytes = 192u * 1024u * 1024u;
    std::ifstream input(cdmw_native_path(fbx_path), std::ios::binary | std::ios::ate);
    if (!input) {
        throw std::runtime_error("cannot open FBX file: " + fbx_path);
    }
    const std::streamoff raw_size = input.tellg();
    if (raw_size <= 0) {
        throw std::runtime_error("FBX file is empty: " + fbx_path);
    }
    if (static_cast<std::size_t>(raw_size) > kMaxFbxBytes) {
        throw std::runtime_error("FBX file exceeds 192 MB limit");
    }
    std::vector<uint8_t> bytes(static_cast<std::size_t>(raw_size));
    input.seekg(0, std::ios::beg);
    if (!input.read(reinterpret_cast<char*>(bytes.data()), raw_size)) {
        throw std::runtime_error("failed reading FBX file bytes");
    }

    ufbx_load_opts opts{};
    opts.file_format = UFBX_FILE_FORMAT_FBX;
    opts.ignore_embedded = true;
    opts.ignore_geometry = true;
    opts.node_depth_limit = 256;
    opts.temp_allocator.memory_limit = 256u * 1024u * 1024u;
    opts.result_allocator.memory_limit = 256u * 1024u * 1024u;
    opts.target_axes = ufbx_axes_right_handed_y_up;
    opts.target_unit_meters = 1.0;
    opts.inherit_mode_handling = UFBX_INHERIT_MODE_HANDLING_COMPENSATE;

    ufbx_error error{};
    std::unique_ptr<ufbx_scene, void (*)(ufbx_scene*)> scene(
        ufbx_load_memory(bytes.data(), bytes.size(), &opts, &error),
        &ufbx_free_scene
    );
    if (!scene) {
        char err_buf[512]{};
        ufbx_format_error(err_buf, sizeof(err_buf), &error);
        const std::string detail = err_buf[0] != '\0' ? std::string(err_buf) : "unknown ufbx error";
        throw std::runtime_error("failed to parse FBX: " + detail);
    }

    const std::size_t node_count = scene->nodes.count;
    if (node_count == 0 || node_count > 32768) {
        throw std::runtime_error("FBX node count is empty or exceeds 32768");
    }
    if (scene->anim_stacks.count == 0) {
        throw std::runtime_error("The FBX holds no animation stacks.");
    }

    const std::vector<std::size_t> ordered = fbx_topological_nodes(scene.get());
    std::vector<bool> skinned_nodes(node_count, false);
    for (std::size_t ci = 0; ci < scene->skin_clusters.count; ++ci) {
        const ufbx_skin_cluster* cluster = scene->skin_clusters.data[ci];
        if (cluster->bone_node != nullptr && cluster->bone_node->typed_id < node_count) {
            skinned_nodes[cluster->bone_node->typed_id] = true;
        }
    }

    auto write_nodes_and_takes = [&](std::ostringstream& out) {
        out << "\"nodes\":[";
        for (std::size_t i = 0; i < node_count; ++i) {
            if (i > 0) out << ",";
            const ufbx_node* node = scene->nodes.data[i];
            const std::string name = node->name.data ? std::string(node->name.data, node->name.length) : ("node_" + std::to_string(i));
            const int parent_id = (node->parent != nullptr && node->parent->typed_id < node_count)
                ? static_cast<int>(node->parent->typed_id)
                : -1;
            out << "{\"id\":";
            write_int(out, static_cast<int>(i));
            out << ",\"name\":";
            write_escaped(out, name);
            out << ",\"parent\":";
            write_int(out, parent_id);
            out << ",\"is_bone\":" << (node->bone != nullptr ? "true" : "false")
                << ",\"is_skinned\":" << (skinned_nodes[i] ? "true" : "false") << "}";
        }
        out << "],\"takes\":[";
        for (std::size_t ti = 0; ti < scene->anim_stacks.count; ++ti) {
            if (ti > 0) out << ",";
            const ufbx_anim_stack* stack = scene->anim_stacks.data[ti];
            const std::string tname = (stack->name.data && stack->name.length > 0)
                ? std::string(stack->name.data, stack->name.length)
                : ("Take " + std::to_string(ti + 1));
            const double t_begin = std::isfinite(stack->time_begin) ? stack->time_begin : 0.0;
            const double t_end = std::isfinite(stack->time_end) ? std::max(t_begin, stack->time_end) : t_begin;
            const double dur = std::max(0.0, t_end - t_begin);
            const std::vector<std::size_t> anim_ids = fbx_animated_node_ids(stack, node_count);
            out << "{\"index\":";
            write_int(out, static_cast<int>(ti));
            out << ",\"name\":";
            write_escaped(out, tname);
            out << ",\"time_begin\":";
            write_g17(out, t_begin);
            out << ",\"time_end\":";
            write_g17(out, t_end);
            out << ",\"duration\":";
            write_g17(out, dur);
            out << ",\"animated_node_ids\":[";
            for (std::size_t ai = 0; ai < anim_ids.size(); ++ai) {
                if (ai > 0) out << ",";
                write_int(out, static_cast<int>(anim_ids[ai]));
            }
            out << "]}";
        }
        out << "]";
    };

    if (mode == "inspect") {
        std::ostringstream out;
        out << "{\"status\":\"ok\",\"backend\":\"cdmw_mesh_core_0.1\",\"operation\":\"fbx_motion\",\"mode\":\"inspect\",";
        write_nodes_and_takes(out);
        out << "}";
        return out.str();
    }

    const std::string output_binary_path = string_or(root.get("output_binary_path"), "");
    if (output_binary_path.empty()) {
        throw std::runtime_error("missing output_binary_path for fbx_motion sample mode");
    }
    const int take_index = int_or(root.get("take_index"), 0);
    if (take_index < 0 || static_cast<std::size_t>(take_index) >= scene->anim_stacks.count) {
        throw std::runtime_error("take_index out of range");
    }
    const double fps = std::clamp(number_or(root.get("fps"), 30.0), 1.0, 240.0);
    const ufbx_anim_stack* stack = scene->anim_stacks.data[static_cast<std::size_t>(take_index)];
    const std::string take_name = (stack->name.data && stack->name.length > 0)
        ? std::string(stack->name.data, stack->name.length)
        : ("Take " + std::to_string(take_index + 1));

    const double t_begin = std::isfinite(stack->time_begin) ? stack->time_begin : 0.0;
    const double t_end = std::isfinite(stack->time_end) ? std::max(t_begin, stack->time_end) : t_begin;
    const double duration = std::max(0.0, t_end - t_begin);
    if (duration > 1800.0) {
        throw std::runtime_error("FBX animation exceeds 30 minute duration limit");
    }

    const int frame_count = std::max(1, static_cast<int>(std::llround(duration * fps)) + 1);
    if (frame_count > 120000) {
        throw std::runtime_error("FBX sampled frame count exceeds 120000");
    }

    // Build candidate rest-pose worlds (default, skin clusters, bind poses, neutral Pre/PostRotation).
    std::vector<ufbx_matrix> default_locals(node_count);
    std::vector<ufbx_matrix> default_worlds(node_count);
    for (std::size_t i = 0; i < node_count; ++i) {
        default_locals[i] = scene->nodes.data[i]->node_to_parent;
    }
    auto fill_world = [&](std::vector<ufbx_matrix>& world, const std::vector<bool>& known, const std::vector<ufbx_matrix>& locals) {
        for (const std::size_t idx : ordered) {
            if (known[idx]) continue;
            const ufbx_node* node = scene->nodes.data[idx];
            if (node->parent != nullptr && node->parent->typed_id < node_count) {
                world[idx] = ufbx_matrix_mul(&world[node->parent->typed_id], &locals[idx]);
            } else {
                world[idx] = locals[idx];
            }
        }
    };
    fill_world(default_worlds, std::vector<bool>(node_count, false), default_locals);

    std::vector<std::vector<ufbx_matrix>> candidates;
    candidates.push_back(default_worlds);

    if (scene->skin_clusters.count > 0) {
        std::vector<ufbx_matrix> world = default_worlds;
        std::vector<bool> known(node_count, false);
        for (std::size_t ci = 0; ci < scene->skin_clusters.count; ++ci) {
            const ufbx_skin_cluster* cluster = scene->skin_clusters.data[ci];
            if (cluster->bone_node != nullptr && cluster->bone_node->typed_id < node_count) {
                world[cluster->bone_node->typed_id] = cluster->bind_to_world;
                known[cluster->bone_node->typed_id] = true;
            }
        }
        fill_world(world, known, default_locals);
        candidates.push_back(std::move(world));
    }

    for (std::size_t pi = 0; pi < scene->poses.count; ++pi) {
        const ufbx_pose* pose = scene->poses.data[pi];
        if (!pose->is_bind_pose) continue;
        std::vector<ufbx_matrix> world = default_worlds;
        std::vector<bool> known(node_count, false);
        for (std::size_t bi = 0; bi < pose->bone_poses.count; ++bi) {
            const ufbx_bone_pose& bp = pose->bone_poses.data[bi];
            if (bp.bone_node != nullptr && bp.bone_node->typed_id < node_count) {
                world[bp.bone_node->typed_id] = bp.bone_to_world;
                known[bp.bone_node->typed_id] = true;
            }
        }
        fill_world(world, known, default_locals);
        candidates.push_back(std::move(world));
    }

    {
        std::vector<ufbx_matrix> neutral_locals = default_locals;
        bool any_bone = false;
        for (std::size_t i = 0; i < node_count; ++i) {
            const ufbx_node* node = scene->nodes.data[i];
            if (node->bone == nullptr || node->is_root) continue;
            any_bone = true;
            ufbx_transform tr = node->local_transform;
            const ufbx_vec3 pre_deg = ufbx_find_vec3(&node->props, "PreRotation", ufbx_zero_vec3);
            const ufbx_vec3 post_deg = ufbx_find_vec3(&node->props, "PostRotation", ufbx_zero_vec3);
            const ufbx_quat pre_q = ufbx_euler_to_quat(pre_deg, UFBX_ROTATION_ORDER_XYZ);
            ufbx_quat post_q = ufbx_euler_to_quat(post_deg, UFBX_ROTATION_ORDER_XYZ);
            post_q.x = -post_q.x;
            post_q.y = -post_q.y;
            post_q.z = -post_q.z;
            tr.rotation = ufbx_quat_mul(pre_q, post_q);
            neutral_locals[i] = ufbx_transform_to_matrix(&tr);
        }
        if (any_bone) {
            std::vector<ufbx_matrix> world(node_count);
            fill_world(world, std::vector<bool>(node_count, false), neutral_locals);
            candidates.push_back(std::move(world));
        }
    }

    const std::size_t candidate_count = candidates.size();
    const std::size_t total_floats = (candidate_count + static_cast<std::size_t>(frame_count)) * node_count * 7u;
    std::vector<float> packed;
    packed.reserve(total_floats);

    for (const auto& cand_world : candidates) {
        for (std::size_t i = 0; i < node_count; ++i) {
            const auto pose7 = fbx_pack_world_pose(cand_world[i]);
            packed.insert(packed.end(), pose7.begin(), pose7.end());
        }
    }

    std::vector<ufbx_matrix> frame_world(node_count);
    for (int f = 0; f < frame_count; ++f) {
        const double at = frame_count > 1
            ? (t_begin + duration * (static_cast<double>(f) / static_cast<double>(frame_count - 1)))
            : t_begin;
        for (const std::size_t idx : ordered) {
            const ufbx_node* node = scene->nodes.data[idx];
            ufbx_matrix local = node->node_to_parent;
            if (!node->is_root) {
                const ufbx_transform eval = ufbx_evaluate_transform(stack->anim, node, at);
                local = ufbx_transform_to_matrix(&eval);
            }
            if (node->parent != nullptr && node->parent->typed_id < node_count) {
                frame_world[idx] = ufbx_matrix_mul(&frame_world[node->parent->typed_id], &local);
            } else {
                frame_world[idx] = local;
            }
        }
        for (std::size_t i = 0; i < node_count; ++i) {
            const auto pose7 = fbx_pack_world_pose(frame_world[i]);
            packed.insert(packed.end(), pose7.begin(), pose7.end());
        }
    }

    const std::filesystem::path out_path = cdmw_native_path(output_binary_path);
    if (out_path.has_parent_path()) {
        std::filesystem::create_directories(out_path.parent_path());
    }
    std::ofstream bin_out(out_path, std::ios::binary | std::ios::trunc);
    if (!bin_out) {
        throw std::runtime_error("cannot open binary output file: " + output_binary_path);
    }
    const std::size_t binary_bytes = packed.size() * sizeof(float);
    if (binary_bytes > 0) {
        bin_out.write(reinterpret_cast<const char*>(packed.data()), static_cast<std::streamsize>(binary_bytes));
        if (!bin_out) {
            throw std::runtime_error("failed writing FBX motion binary output");
        }
    }

    std::ostringstream out;
    out << "{\"status\":\"ok\",\"backend\":\"cdmw_mesh_core_0.1\",\"operation\":\"fbx_motion\",\"mode\":\"sample\",";
    write_nodes_and_takes(out);
    out << ",\"take_index\":";
    write_int(out, take_index);
    out << ",\"take_name\":";
    write_escaped(out, take_name);
    out << ",\"fps\":";
    write_g17(out, fps);
    out << ",\"duration\":";
    write_g17(out, duration);
    out << ",\"frame_count\":";
    write_int(out, frame_count);
    out << ",\"candidate_count\":";
    write_int(out, static_cast<int>(candidate_count));
    out << ",\"node_count\":";
    write_int(out, static_cast<int>(node_count));
    out << ",\"binary_path\":";
    write_escaped(out, output_binary_path);
    out << ",\"binary_bytes\":";
    write_int(out, static_cast<int>(binary_bytes));
    out << "}";
    return out.str();
}
