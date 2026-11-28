static void run_base_layer_material_companion_contract_self_test() {
    TextureBinding layer_base;
    layer_base.role = "base";
    layer_base.source_path = "cd_metal_rust_01.dds";
    layer_base.archive_path = "character/texture/cd_metal_rust_01.dds";
    layer_base.parameter_name = "_grimeDiffuseTextureB";
    layer_base.layer_role = "grime";
    layer_base.layer_channel = "b";
    layer_base.sidecar_path = "character/modelproperty/sword_0002.pac_xml";
    layer_base.material_wrapper_index = 1;
    layer_base.shader_rule = "standard_v2";

    TextureBinding color_selector;
    color_selector.role = "material";
    color_selector.source_path = "cd_phm_01_handle_0023_ma.dds";
    color_selector.archive_path = "character/texture/cd_phm_01_handle_0023_ma.dds";
    color_selector.parameter_name = "_colorBlendingMaskTexture";
    color_selector.layer_role = "material_response";
    color_selector.layer_channel = "b";
    color_selector.sidecar_path = layer_base.sidecar_path;
    color_selector.material_wrapper_index = layer_base.material_wrapper_index;

    TextureBinding wrong_wrapper_surface;
    wrong_wrapper_surface.role = "material";
    wrong_wrapper_surface.source_path = "wrong_wrapper_sp.dds";
    wrong_wrapper_surface.parameter_name = "_grimeMaterialTextureB";
    wrong_wrapper_surface.layer_role = layer_base.layer_role;
    wrong_wrapper_surface.layer_channel = layer_base.layer_channel;
    wrong_wrapper_surface.sidecar_path = layer_base.sidecar_path;
    wrong_wrapper_surface.material_wrapper_index = 2;

    TextureBinding wrong_channel_surface = wrong_wrapper_surface;
    wrong_channel_surface.source_path = "wrong_channel_sp.dds";
    wrong_channel_surface.layer_channel = "r";
    wrong_channel_surface.material_wrapper_index = layer_base.material_wrapper_index;

    TextureBinding exact_surface = wrong_wrapper_surface;
    exact_surface.source_path = "cd_metal_rust_01_sp.dds";
    exact_surface.archive_path = "character/texture/cd_metal_rust_01_sp.dds";
    exact_surface.material_wrapper_index = layer_base.material_wrapper_index;

    TextureBinding owner_normal;
    owner_normal.role = "normal";
    owner_normal.source_path = "cd_phm_01_handle_0023_n.dds";
    owner_normal.archive_path = "character/texture/cd_phm_01_handle_0023_n.dds";
    owner_normal.parameter_name = "_normalTexture";
    owner_normal.layer_role = "normal";
    owner_normal.sidecar_path = layer_base.sidecar_path;
    owner_normal.material_wrapper_index = layer_base.material_wrapper_index;

    TextureBinding exact_normal = owner_normal;
    exact_normal.source_path = "cd_metal_rust_01_n.dds";
    exact_normal.archive_path = "character/texture/cd_metal_rust_01_n.dds";
    exact_normal.parameter_name = "_grimeNormalTextureB";
    exact_normal.layer_role = layer_base.layer_role;
    exact_normal.layer_channel = layer_base.layer_channel;

    TextureBinding owner_height;
    owner_height.role = "height";
    owner_height.source_path = "cd_phm_01_handle_0023_disp.dds";
    owner_height.archive_path = "character/texture/cd_phm_01_handle_0023_disp.dds";
    owner_height.parameter_name = "_heightTexture";
    owner_height.layer_role = "height";
    owner_height.sidecar_path = layer_base.sidecar_path;
    owner_height.material_wrapper_index = layer_base.material_wrapper_index;

    TextureBinding exact_height = owner_height;
    exact_height.source_path = "cd_metal_rust_01_disp.dds";
    exact_height.archive_path = "character/texture/cd_metal_rust_01_disp.dds";
    exact_height.parameter_name = "_grimeHeightTextureB";
    exact_height.layer_role = layer_base.layer_role;
    exact_height.layer_channel = layer_base.layer_channel;

    const std::vector<TextureBinding> layer_bindings{
        layer_base,
        color_selector,
        wrong_wrapper_surface,
        wrong_channel_surface,
        exact_surface,
        owner_normal,
        exact_normal,
        owner_height,
        exact_height,
    };
    std::vector<const TextureBinding*> layer_refs;
    for (const TextureBinding& binding : layer_bindings) layer_refs.push_back(&binding);
    NativeSubmesh mesh;
    NativeMaterialHints hints;
    const std::vector<MaterialLayer> compiled = compile_material_layers(
        layer_refs,
        mesh,
        &layer_bindings[0],
        &layer_bindings[5],
        &layer_bindings[1],
        &layer_bindings[7],
        nullptr,
        hints,
        "mesh_base_first");
    require_material_contract(
        !compiled.empty()
            && compiled.front().material_source == exact_surface.source_path
            && compiled.front().material_archive_path == exact_surface.archive_path
            && compiled.front().normal_source == exact_normal.source_path
            && compiled.front().normal_archive_path == exact_normal.archive_path
            && compiled.front().height_source == exact_height.source_path
            && compiled.front().height_archive_path == exact_height.archive_path,
        "layer-channel base did not select its exact same-wrapper auxiliary companions");

    run_layer_base_rejects_global_auxiliaries_self_test(layer_bindings, mesh, hints);

    TextureBinding direct_base = layer_base;
    direct_base.source_path = "direct_base.dds";
    direct_base.parameter_name = "_baseColorTexture";
    direct_base.layer_role = "base";
    direct_base.layer_channel.clear();
    TextureBinding direct_surface = color_selector;
    direct_surface.source_path = "direct_sp.dds";
    direct_surface.archive_path = "character/texture/direct_sp.dds";
    direct_surface.parameter_name = "_materialTexture";
    direct_surface.layer_role = "material_response";
    direct_surface.layer_channel.clear();
    direct_surface.packed_channels = "g=roughness,b=metalness";
    direct_surface.source_authority = "exact_sidecar";
    const std::vector<const TextureBinding*> direct_refs{
        &direct_base, &direct_surface, &owner_normal, &owner_height};
    const std::vector<MaterialLayer> direct = compile_material_layers(
        direct_refs,
        mesh,
        &direct_base,
        &owner_normal,
        &direct_surface,
        &owner_height,
        nullptr,
        hints,
        "mesh_base_first");
    require_material_contract(
        !direct.empty()
            && direct.front().material_source == direct_surface.source_path
            && direct.front().normal_source == owner_normal.source_path
            && direct.front().height_source == owner_height.source_path,
        "ordinary direct surface inputs were displaced by layer companion selection");
}

static void run_layer_selector_surface_authority_contract_self_test() {
    NativeSubmesh mesh;
    mesh.name = "CD_PHM_01_Handle_0023_mg";
    mesh.material = mesh.name;

    TextureBinding color_selector;
    color_selector.role = "material";
    color_selector.source_path = "cd_phm_01_handle_0023_ma.dds";
    color_selector.archive_path = "character/texture/cd_phm_01_handle_0023_ma.dds";
    color_selector.texture_name = "cd_phm_01_handle_0023_ma.dds";
    color_selector.parameter_name = "_colorBlendingMaskTexture";
    color_selector.packed_channels = "layer:color_blending_mask";
    color_selector.semantic_type = "packed_material";
    color_selector.semantic_subtype = "material_mask";
    color_selector.material_name = mesh.material;

    TextureBinding detail_selector = color_selector;
    detail_selector.source_path = "cd_phm_01_handle_0023_mg.dds";
    detail_selector.archive_path = "character/texture/cd_phm_01_handle_0023_mg.dds";
    detail_selector.texture_name = "cd_phm_01_handle_0023_mg.dds";
    detail_selector.parameter_name = "_detailMaskTexture";
    detail_selector.packed_channels = "layer:detail_grime_dye_mask";
    detail_selector.semantic_type = "detail_mask";
    detail_selector.semantic_subtype = "detail_mask";

    TextureBinding exact_layer_surface = color_selector;
    exact_layer_surface.source_path = "cd_metal_rust_01_sp.dds";
    exact_layer_surface.archive_path = "character/texture/cd_metal_rust_01_sp.dds";
    exact_layer_surface.texture_name = "cd_metal_rust_01_sp.dds";
    exact_layer_surface.parameter_name = "_grimeMaterialTextureB";
    exact_layer_surface.packed_channels = "layer:material_response,g=roughness,b=metalness";
    exact_layer_surface.semantic_subtype = "material_mask";
    exact_layer_surface.layer_role = "grime";
    exact_layer_surface.layer_channel = "b";

    TextureBinding global_surface = exact_layer_surface;
    global_surface.source_path = "authored_orm.dds";
    global_surface.archive_path = "character/texture/authored_orm.dds";
    global_surface.texture_name = "authored_orm.dds";
    global_surface.parameter_name = "_materialTexture";
    global_surface.packed_channels = "r=occlusion,g=roughness,b=metalness";
    global_surface.layer_role.clear();
    global_surface.layer_channel.clear();

    require_material_contract(
        binding_is_layer_selector_mask(color_selector)
            && binding_is_layer_selector_mask(detail_selector),
        "PAC _ma/_mg selector masks lost their layer-mask classification");
    require_material_contract(
        support_binding_rejected_before_scoring(
            color_selector, mesh, "material", false, nullptr)
            && support_binding_rejected_before_scoring(
                detail_selector, mesh, "material", false, nullptr),
        "PAC _ma/_mg selector masks remained eligible for the global material slot");
    require_material_contract(
        !promoted_global_material_response(&color_selector)
            && !promoted_global_material_response(&detail_selector)
            && material_response_disposition(&color_selector, nullptr, "metal") == "layer_only"
            && material_response_disposition(&detail_selector, nullptr, "metal") == "layer_only",
        "PAC layer selectors were promoted to roughness/metalness authority");
    require_material_contract(
        !binding_is_layer_selector_mask(exact_layer_surface)
            && !promoted_global_material_response(&exact_layer_surface)
            && binding_declares_readable_surface_response(&exact_layer_surface)
            && material_response_disposition(&exact_layer_surface, nullptr, "metal") == "layer_only",
        "exact _sp layer companion lost its packed-surface authority");
    require_material_contract(
        promoted_global_material_response(&global_surface)
            && material_response_disposition(&global_surface, nullptr, "metal")
                == "promoted_metallic_roughness",
        "authored global ORM response was rejected with the selector masks");

    const std::vector<TextureBinding> candidates{color_selector, exact_layer_surface};
    require_material_contract(
        best_binding_for_role(candidates, mesh, "material") == nullptr,
        "PAC masked _sp layer companion remained eligible for the global material slot");
}

static void run_embedded_mesh_owner_contract_self_test() {
    NativeSubmesh first;
    first.source_model_path = "character/model/component_a.pac";
    first.source_local_submesh_index = 3;
    NativeSubmesh second = first;
    second.source_local_submesh_index = 4;
    const std::string first_owner = embedded_mesh_owner_id(first, first.source_model_path);
    const std::string second_owner = embedded_mesh_owner_id(second, second.source_model_path);
    require_material_contract(
        !first_owner.empty()
            && first_owner.size() <= 64
            && first_owner != second_owner
            && embedded_mesh_owner_index(first) == 3,
        "embedded mesh texture lost its deterministic owning submesh identity");

    TextureBinding first_edge;
    first_edge.owner_wrapper_item_id = first_owner;
    first_edge.parameter_name = "embedded_mesh_reference";
    first_edge.archive_path = "character/texture/shared.dds";
    TextureBinding duplicate = first_edge;
    TextureBinding other_owner = first_edge;
    other_owner.owner_wrapper_item_id = second_owner;
    TextureBinding other_parameter = first_edge;
    other_parameter.parameter_name = "_detailDiffuseMaskR";
    TextureBinding other_path = first_edge;
    other_path.archive_path = "character/texture/other.dds";
    require_material_contract(
        native_texture_edge_key(first_edge) == native_texture_edge_key(duplicate)
            && native_texture_edge_key(first_edge) != native_texture_edge_key(other_owner)
            && native_texture_edge_key(first_edge) != native_texture_edge_key(other_parameter)
            && native_texture_edge_key(first_edge) != native_texture_edge_key(other_path),
        "native texture edge dedupe did not preserve owner, parameter, and DDS path");
}

static void run_skin_detail_support_contract_self_test() {
    require_material_contract(
        role_from_parameter_shader_and_name(
            "_skinDetailMaskTexture", "skin", "body_m.dds") == "detail"
            && role_from_parameter_shader_and_name(
                "_skinDetailNormalTexture", "skin", "skin_detail_n.dds") == "normal"
            && role_from_parameter_shader_and_name(
                "_skinDetailMaterialTexture", "skin", "skin_detail_sp.dds") == "specular",
        "skin detail parameters lost their exact support roles");
    require_material_contract(
        layer_channel_from_parameter("_skinDetailMaskTexture") == "r",
        "skin detail mask did not retain its authored red channel");

    const std::vector<MaterialParameterRecord> head_parameters{
        {"float", "_skinDetailOpacity", "1.0", 1.0f, true},
        {"float", "_skinDetailScale", ".05", 0.05f, true},
    };
    const std::vector<MaterialParameterRecord> body_parameters{
        {"float", "_skinDetailOpacity", "1.0", 1.0f, true},
        {"float", "_skinDetailScale", ".02", 0.02f, true},
    };
    require_material_contract(
        std::abs(layer_weight_from_parameters(head_parameters, "detail", "r") - 1.0f) < 0.0001f
            && std::abs(skin_detail_scale_from_parameters(head_parameters) - 0.05f) < 0.0001f
            && std::abs(skin_detail_scale_from_parameters(body_parameters) - 0.02f) < 0.0001f,
        "skin detail opacity and scale were merged or clamped to generic detail defaults");

    TextureBinding base;
    base.role = "base";
    base.source_path = "body.dds";
    base.archive_path = "character/texture/body.dds";
    base.parameter_name = "_baseColorTexture";
    base.shader_family = "SkinnedMeshSkin";
    base.shader_rule = "skin";
    base.sidecar_path = "character/modelproperty/body.pac_xml";
    base.material_wrapper_index = 2;

    TextureBinding selector = base;
    selector.role = "detail";
    selector.source_path = "body_m.dds";
    selector.archive_path = "character/texture/body_m.dds";
    selector.parameter_name = "_skinDetailMaskTexture";
    selector.layer_role = "detail";
    selector.layer_channel = "r";
    selector.layer_weight = 1.0f;
    selector.detail_scale = 0.02f;
    selector.material_output_quality = "exact";
    selector.source_authority = "exact_sidecar";
    selector.packed_channels = "layer:detail_grime_dye_mask";

    TextureBinding detail_normal = selector;
    detail_normal.role = "normal";
    detail_normal.source_path = "skin_detail_n.dds";
    detail_normal.archive_path = "character/texture/skin_detail_n.dds";
    detail_normal.parameter_name = "_skinDetailNormalTexture";
    detail_normal.packed_channels = "normal_xy";

    TextureBinding detail_material = selector;
    detail_material.role = "specular";
    detail_material.source_path = "skin_detail_sp.dds";
    detail_material.archive_path = "character/texture/skin_detail_sp.dds";
    detail_material.parameter_name = "_skinDetailMaterialTexture";
    detail_material.packed_channels = "layer:material_response,g=roughness";

    const std::vector<TextureBinding> bindings{base, selector, detail_normal, detail_material};
    std::vector<const TextureBinding*> refs;
    for (const TextureBinding& binding : bindings) refs.push_back(&binding);
    NativeSubmesh mesh;
    mesh.material = "CD_PHM_00_Nude_0001";
    NativeMaterialHints hints;
    const std::vector<MaterialLayer> layers = compile_material_layers(
        refs, mesh, &bindings[0], nullptr, nullptr, nullptr, nullptr, hints, "mesh_base_first");
    require_material_contract(
        layers.size() == 2
            && layers[1].layer_role == "skin_detail"
            && layers[1].layer_channel == "r"
            && layers[1].diffuse_source.empty()
            && layers[1].mask_source == selector.source_path
            && layers[1].normal_source == detail_normal.source_path
            && layers[1].material_source == detail_material.source_path
            && std::abs(layers[1].weight - 1.0f) < 0.0001f
            && std::abs(layers[1].detail_scale - 0.02f) < 0.0001f,
        "held skin shader did not publish its support-only detail layer");
    require_material_contract(
        binding_is_layer_selector_mask(selector)
            && best_binding_for_role(bindings, mesh, "normal") == nullptr
            && best_binding_for_role(bindings, mesh, "specular") == nullptr,
        "skin support inputs escaped into whole-surface material slots");
}

static TextureBinding exact_layer_contract_binding(
    const std::string& role,
    const std::string& parameter,
    const std::string& source,
    const std::string& layer_role,
    const std::string& layer_channel,
    const std::string& shader_rule,
    int wrapper_index
) {
    TextureBinding binding;
    binding.role = role;
    binding.parameter_name = parameter;
    binding.source_path = source;
    binding.archive_path = "character/texture/" + source;
    binding.texture_name = source;
    binding.layer_role = layer_role;
    binding.layer_channel = layer_channel;
    binding.shader_rule = shader_rule;
    binding.shader_family = shader_rule == "emissive"
        ? "SkinnedMeshEmissive_Ver2" : "SkinnedMeshStandard";
    binding.sidecar_path = "character/modelproperty/weapon/layered_owner.pac_xml";
    binding.sidecar_kind = ".pac_xml";
    binding.material_name = "layered_owner";
    binding.material_wrapper_index = wrapper_index;
    binding.material_wrapper_order_authoritative = true;
    binding.source_authority = "exact_sidecar";
    binding.material_output_quality = "exact";
    binding.layer_weight = 0.45f;
    if (normalized_key(parameter) == "colorblendingmasktexture") {
        binding.packed_channels = "layer:color_blending_mask";
    } else if (normalized_key(parameter) == "detailmasktexture") {
        binding.packed_channels = "layer:detail_grime_dye_mask";
    }
    return binding;
}

static void run_exact_layer_owner_stack_contract_self_test() {
    NativeSubmesh mesh;
    mesh.name = "CD_WP_02_2H_0001";
    mesh.material = "layered_owner";
    mesh.source_model_path = "character/model/weapon/layered_owner.pac";
    mesh.source_local_submesh_index = 0;

    std::vector<TextureBinding> bindings;
    bindings.push_back(exact_layer_contract_binding(
        "base", "_baseColorTexture", "owner_base.dds", "base", "r", "emissive", 0));
    bindings.push_back(exact_layer_contract_binding(
        "detail", "_detailMaskTexture", "owner_detail_mask.dds", "detail", "b", "emissive", 0));
    bindings.push_back(exact_layer_contract_binding(
        "material", "_colorBlendingMaskTexture", "owner_color_region_mask.dds", "material_response", "b", "emissive", 0));
    bindings.push_back(exact_layer_contract_binding(
        "height", "_heightTexture", "owner_global_height.dds", "height", "r", "emissive", 0));

    for (const std::string& role : {std::string("detail"), std::string("grime")}) {
        for (char channel_char : std::string("rgb")) {
            const std::string channel(1, channel_char);
            const std::string title_channel(1, static_cast<char>(std::toupper(
                static_cast<unsigned char>(channel_char))));
            bindings.push_back(exact_layer_contract_binding(
                "base", "_" + role + "DiffuseMask" + title_channel,
                role + "_diffuse_" + channel + ".dds", role, channel, "emissive", 0));
            bindings.push_back(exact_layer_contract_binding(
                "normal", "_" + role + "NormalMask" + title_channel,
                role + "_normal_" + channel + ".dds", role, channel, "emissive", 0));
            bindings.push_back(exact_layer_contract_binding(
                "material", "_" + role + "MaterialMask" + title_channel,
                role + "_material_" + channel + ".dds", role, channel, "emissive", 0));
            bindings.push_back(exact_layer_contract_binding(
                "height", "_" + role + "HeightMask" + title_channel,
                role + "_height_" + channel + ".dds", role, channel, "emissive", 0));
        }
    }
    bindings.push_back(exact_layer_contract_binding(
        "normal", "_detailNormalMaskG", "wrong_wrapper_normal.dds",
        "detail", "g", "emissive", 1));
    bindings.push_back(exact_layer_contract_binding(
        "height", "_detailHeightMaskR", "wrong_channel_height.dds",
        "detail", "r", "emissive", 0));
    bindings.push_back(exact_layer_contract_binding(
        "base", "_detailDiffuseMaskG", "wrong_wrapper_diffuse.dds",
        "detail", "g", "emissive", 1));

    std::vector<const TextureBinding*> refs;
    for (const TextureBinding& binding : bindings) refs.push_back(&binding);
    NativeMaterialHints hints;
    const std::vector<MaterialLayer> layers = compile_material_layers(
        refs, mesh, &bindings[0], nullptr, nullptr, &bindings[3], nullptr,
        hints, "mesh_base_first");
    require_material_contract(
        layers.size() == 7,
        "exact emissive owner stack did not preserve all six authored overlays");
    for (size_t index = 1; index < layers.size(); ++index) {
        const MaterialLayer& layer = layers[index];
        const bool detail_layer = layer.layer_role == "detail";
        require_material_contract(
            !layer.diffuse_source.empty()
                && !layer.normal_source.empty()
                && !layer.material_source.empty()
                && !layer.height_source.empty()
                && layer.height_source != bindings[3].source_path
                && layer.normal_source != "wrong_wrapper_normal.dds"
                && layer.diffuse_source != "wrong_wrapper_diffuse.dds"
                && (!detail_layer
                    || (layer.mask_source == bindings[2].source_path
                        && layer.mask_parameter == bindings[2].parameter_name)),
            "exact layer companion escaped its sidecar, wrapper, role, or channel");
    }
    bindings[1].source_path = "cd_common_default_mg.dds";
    bindings[1].archive_path = "character/texture/cd_common_default_mg.dds";
    bindings[1].texture_name = "cd_common_default_mg.dds";
    bindings[2].source_path = "temp_r.dds";
    bindings[2].archive_path = "character/texture/temp_r.dds";
    bindings[2].texture_name = "temp_r.dds";
    bindings[2].packed_channels.clear();
    const auto constant_selector_layers = compile_material_layers(
        refs, mesh, &bindings[0], nullptr, nullptr, &bindings[3], nullptr,
        hints, "mesh_base_first");
    require_material_contract(constant_selector_layers.size() == 7,
        "constant exact colour selector lost its authored layers");
    for (const auto& layer : constant_selector_layers) {
        if (layer.layer_role != "detail") continue;
        require_material_contract(layer.mask_source == "temp_r.dds",
            "generic detail mask displaced an exact constant colour selector");
    }
}

static void run_layered_garment_colour_contract_self_test() {
    NativeSubmesh mesh;
    mesh.name = "CD_PHW_00_Hand_0137_00";
    mesh.material = mesh.name;
    mesh.source_model_path = "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0137.pac";
    mesh.source_local_submesh_index = 0;
    const auto parameters = extract_material_parameters(
        "<MaterialParameterByte4 _name=\"_dyeingGlobalOpacity\" _value=\"16777215\"/>"
        "<MaterialParameterByte4 _name=\"_dyeingPropertyBlend\" _value=\"0\"/>"
        "<MaterialParameterByte4 _name=\"_grimeBlendingParameterR\" _value=\"2147483648\"/>"
        "<MaterialParameterByte4 _name=\"_grimeBlendingOpacityParameter1\" _value=\"0\"/>"
        "<MaterialParameterByte4 _name=\"_grimeBlendingOpacityParameter\" _value=\"4278255360\"/>"
        "<MaterialParameterBitFlag32 _name=\"_colorBlendingFlag\" _value=\"4095\"/>");
    std::vector<TextureBinding> bindings{
        exact_layer_contract_binding("base", "_baseColorTexture", "cloth_base.dds", "base", "r", "standard_v2", 0),
        exact_layer_contract_binding("detail", "_detailMaskTexture", "cloth_detail_mask.dds", "detail", "b", "standard_v2", 0),
        exact_layer_contract_binding("material", "_colorBlendingMaskTexture", "cloth_selector.dds", "material_response", "b", "standard_v2", 0),
        exact_layer_contract_binding("base", "_grimeDiffuseTextureR", "grime_diffuse_r.dds", "grime", "r", "standard_v2", 0),
        exact_layer_contract_binding("base", "_detailDiffuseMaskR", "detail_diffuse_r.dds", "detail", "r", "standard_v2", 0),
    };
    for (auto& binding : bindings) {
        binding.sidecar_path = "character/modelproperty/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0137.pac_xml";
        binding.material_name = mesh.material;
        binding.material_parameters = parameters;
        binding.dds_width = binding.dds_height = 256;
    }
    bindings[0].dds_width = bindings[0].dds_height = 4096;
    std::vector<const TextureBinding*> refs;
    for (const auto& binding : bindings) refs.push_back(&binding);
    const std::vector<const TextureBinding*> layered_refs(refs.begin() + 1, refs.end());
    NativeMaterialHints hints;
    for (const bool has_base : {false, true}) {
        const auto layers = compile_material_layers(has_base ? refs : layered_refs, mesh, has_base ? &bindings[0] : nullptr,
            nullptr, nullptr, nullptr, nullptr, hints, "mesh_base_first");
        require_material_contract(layers.size() == 3,
            ("layered garment lost an authored colour layer: " + std::to_string(layers.size())).c_str());
        require_material_contract(
            std::abs(layers[1].weight - 128.0f / 255.0f) < 0.0001f
                && std::abs(layers[2].weight - 1.0f) < 0.0001f,
            "authored garment opacity was capped, scaled by property blend, or reduced by texture resolution");
    }
    bindings[4].material_parameters = extract_material_parameters(
        "<MaterialParameterByte4 _name=\"_dyeingGlobalOpacity\" _value=\"16777215\"/>"
        "<MaterialParameterBitFlag32 _name=\"_colorBlendingFlag\" _value=\"0\"/>");
    const auto disabled = compile_material_layers(layered_refs, mesh, nullptr, nullptr, nullptr,
        nullptr, nullptr, hints, "mesh_base_first");
    require_material_contract(disabled.size() == 3 && disabled[2].weight == 0.0f,
        "disabled authored garment layer became visible");
    MaterialLayer inferred;
    inferred.weight = 1.0f;
    apply_layer_weight_and_tint_policy(inferred, false, false, false);
    require_material_contract(std::abs(inferred.weight - 0.22f) < 0.0001f,
        "inferred accent layers lost their conservative opacity policy");
}

static void run_cloth_normal_support_contract_self_test() {
    NativeSubmesh mesh;
    mesh.name = "CD_PTM_01_UB_0001";
    mesh.material = "CD_PHM_00_UB_0001";
    mesh.source_model_path = "character/model/1_pc/14_ptm/armor/9_upperbody/cd_ptm_01_ub_0001.pac";
    mesh.source_local_submesh_index = 0;

    TextureBinding base = exact_layer_contract_binding(
        "base", "_baseColorTexture", "cloth_base.dds", "base", "r", "standard", 0);
    base.sidecar_path = "character/modelproperty/1_pc/14_ptm/armor/9_upperbody/cd_ptm_01_ub_0001.pac_xml";
    base.pbd_simulation_material_name = "Lower_Fabric";
    TextureBinding selector = exact_layer_contract_binding(
        "material", "_maskTexture", "cloth_mask.dds", "material_response", "r", "standard", 0);
    selector.sidecar_path = base.sidecar_path;
    selector.pbd_simulation_material_name = base.pbd_simulation_material_name;
    TextureBinding detail_normal = exact_layer_contract_binding(
        "normal", "_detailNormalMaskR", "cloth_detail_n.dds", "detail", "r", "standard", 0);
    detail_normal.sidecar_path = base.sidecar_path;
    detail_normal.pbd_simulation_material_name = base.pbd_simulation_material_name;
    detail_normal.layer_weight = 0.185836f;
    TextureBinding inferred_diffuse = base;
    inferred_diffuse.source_path = "texture_family_sibling.dds";
    inferred_diffuse.archive_path = "character/texture/texture_family_sibling.dds";
    inferred_diffuse.parameter_name = "_baseColorTexture";
    inferred_diffuse.layer_role = "layer";
    inferred_diffuse.source_authority = "inferred_sibling";
    inferred_diffuse.material_output_quality = "inferred";

    const std::vector<TextureBinding> bindings{base, selector, detail_normal, inferred_diffuse};
    std::vector<const TextureBinding*> refs;
    for (const TextureBinding& binding : bindings) refs.push_back(&binding);
    NativeMaterialHints hints;
    const std::vector<MaterialLayer> layers = compile_material_layers(
        refs, mesh, &bindings[0], nullptr, nullptr, nullptr, nullptr,
        hints, "mesh_base_first");
    require_material_contract(
        layers.size() == 2
            && layers[1].layer_role == "cloth_detail"
            && layers[1].layer_channel == "r"
            && layers[1].diffuse_source.empty()
            && layers[1].material_source.empty()
            && layers[1].height_source.empty()
            && layers[1].normal_source == detail_normal.source_path
            && layers[1].mask_source == selector.source_path,
        "cloth support-only normal was dropped or gained an inferred diffuse surface");
}

static void run_shared_hair_identity_contract_self_test() {
    NativeSubmesh hair_uptail;
    hair_uptail.name = "CD_PHW_00_Hair_Uptail_00_0006_02";
    hair_uptail.material = "CD_PHM_00_Hair_0003";
    hair_uptail.source_model_path = "character/model/1_pc/2_phw/head/hair/cd_phw_00_hair_uptail_00_0006_02.pac";
    hair_uptail.source_local_submesh_index = 0;
    TextureBinding shared_hair_base;
    shared_hair_base.role = "base";
    shared_hair_base.source_path = "cd_phm_00_hair_0003.dds";
    shared_hair_base.archive_path = "character/texture/cd_phm_00_hair_0003.dds";
    shared_hair_base.texture_name = "cd_phm_00_hair_0003.dds";
    shared_hair_base.material_name = "CD_PHM_00_Hair_0003";
    shared_hair_base.sidecar_path = "character/modelproperty/1_pc/2_phw/head/hair/cd_phw_00_hair_00_0006_02.pac_xml";
    shared_hair_base.source_authority = "exact_sidecar";
    shared_hair_base.material_wrapper_order_authoritative = true;
    shared_hair_base.material_wrapper_index = 2;
    require_material_contract(
        material_identity_match_score(shared_hair_base, hair_uptail) > 0,
        "exact shared hair material did not cross its authored sibling wrapper");
}

static void run_head_eye_cover_identity_contract_self_test() {
    EntryJob colour_job;
    std::vector<NativeSubmesh> colour_meshes(1);
    std::vector<TextureBinding> colour_bindings(1);
    colour_bindings[0].source_path = "authored.dds";
    colour_bindings[0].role = "base";
    colour_bindings[0].shader_family = "SkinnedMeshStandard";
    PackageWriteState colour_state{colour_job, colour_meshes, colour_bindings};
    PackageBatchState colour_batch;
    colour_batch.mesh = &colour_meshes[0];
    colour_batch.base = &colour_bindings[0];
    colour_batch.bindings = {&colour_bindings[0]};
    prepare_package_batch_material(colour_state, colour_batch);
    require_material_contract(colour_batch.color == std::array<float, 3>{1.0f, 1.0f, 1.0f},
        "geometry placeholder grey darkened an authored texture");
    colour_batch.base = nullptr;
    colour_batch.bindings.clear();
    prepare_package_batch_material(colour_state, colour_batch);
    require_material_contract(colour_batch.color == std::array<float, 3>{0.62f, 0.62f, 0.62f},
        "missing source colour lost its neutral placeholder");
    require_material_contract(shader_rule_for_family("SkinnedMeshBlendHeight") == "standard",
        "authored BlendHeight detail layers were treated as an unknown shader");
    // Every shipped G-buffer permutation of these reads `_materialTexture` G as
    // roughness and B as metalness, so their `_sp` must declare both channels.
    for (const char* family : {"SkinnedMeshFur", "SkinnedMeshAmplifiedGlare", "SkinnedMeshStaticBlendHeight",
                               "SkinnedMeshFur_Ver2", "SkinnedMeshAmplifiedGlare_Ver2", "SkinnedMeshTornCloth_Ver2"}) {
        const std::string rule = shader_rule_for_family(family);
        require_material_contract(
            packed_channels_for_role("material", "creature_sp.dds", "_materialTexture", rule)
                == "g=roughness,b=metalness",
            (std::string(family) + " lost the metalness of its _sp map").c_str());
        require_material_contract(rule != "generic" && rule != "hair",
            (std::string(family) + " kept the hair or generic layer handling").c_str());
    }
    require_material_contract(shader_rule_for_family("SkinnedMeshFur_Ver2") == "standard_v2"
        && shader_rule_for_family("SkinnedMeshTornCloth_Ver2") == "cloth_v2"
        && shader_rule_for_family("SkinnedMeshStaticBlendHeight") == "standard",
        "Ver2 and height-blend creature shaders lost their own surface path");
    // Sail_Ver2 is a Ver2 layer family with the cloth pair; WhiteHornHair is a
    // hair material. Neither name matches the substring rules of their groups.
    require_material_contract(shader_rule_for_family("SkinnedMeshSail_Ver2") == "cloth_v2",
        "Sail_Ver2 fell to the generic rule and lost its colour layers");
    require_material_contract(shader_rule_for_family("SkinnedMeshWhiteHornHair") == "hair",
        "WhiteHornHair fell to the generic rule");
    require_material_contract(
        packed_channels_for_role("material", "horn_sp.dds", "_materialTexture",
            shader_rule_for_family("SkinnedMeshWhiteHornHair"))
            == packed_channels_for_role("material", "hair_sp.dds", "_materialTexture",
                shader_rule_for_family("SkinnedMeshHair")),
        "WhiteHornHair reads its surface map differently from Hair");
    MaterialParameterRecord declared_eye_base;
    declared_eye_base.name = "_baseColorTexture";
    declared_eye_base.texture_path = "eye_ball.dds";
    std::vector<SidecarTextureRef> inferred;
    std::set<std::string> inferred_seen;
    add_support_base_sibling_ref(inferred, inferred_seen, "eye_sp.dds", "_materialTexture",
        "Eye", "SkinnedMeshEye", "owner", 0, {declared_eye_base});
    require_material_contract(inferred.empty(), "a specular sibling replaced the declared eye albedo");
    add_support_base_sibling_ref(inferred, inferred_seen, "eye_sp.dds", "_materialTexture",
        "Eye", "SkinnedMeshEye", "owner", 0, {});
    require_material_contract(inferred.size() == 1, "missing-base fallback was lost");
    std::vector<MaterialParameterRecord> declared_blue;
    for (const char* parameter : {"_detailDiffuseMaskB", "_detailNormalMaskB", "_detailMaterialMaskB", "_detailHeightMaskB"}) {
        MaterialParameterRecord value;
        value.name = parameter;
        value.texture_path = std::string(parameter) + ".dds";
        declared_blue.push_back(value);
    }
    inferred.clear();
    inferred_seen.clear();
    add_layer_family_sibling_refs(inferred, inferred_seen, "shared_green_n.dds", "_detailNormalMaskB",
        "Wing", "SkinnedMeshBlendHeight", "owner", 0, declared_blue);
    require_material_contract(inferred.empty(),
        "a shared normal invented duplicate colour or response maps for an authored channel");
    declared_blue.pop_back();
    add_layer_family_sibling_refs(inferred, inferred_seen, "shared_green_n.dds", "_detailNormalMaskB",
        "Wing", "SkinnedMeshBlendHeight", "owner", 0, declared_blue);
    require_material_contract(inferred.size() == 1 && inferred[0].parameter_name == "_detailHeightMaskB",
        "missing layer companion completion no longer preserves declared slots");
    TextureBinding eye_base;
    eye_base.shader_family = "SkinnedMeshEye";
    eye_base.source_authority = "exact_sidecar";
    eye_base.sidecar_path = "character/modelproperty/eye.pac_xml";
    eye_base.material_wrapper_index = 0;
    eye_base.source_path = "sclera.dds";
    eye_base.parameter_name = "_baseColorTexture";
    TextureBinding iris = eye_base;
    iris.source_path = "iris.dds";
    iris.parameter_name = "_irisDiffuseTexture";
    TextureBinding pupil = eye_base;
    pupil.source_path = "pupil.dds";
    pupil.parameter_name = "_pupilTexture";
    TextureBinding unrelated_iris = iris;
    unrelated_iris.material_wrapper_index = 1;
    unrelated_iris.source_path = "wrong-eye.dds";
    const auto eye_layers = compile_material_layers(
        {&unrelated_iris, &pupil, &eye_base, &iris}, NativeSubmesh{}, &eye_base,
        nullptr, nullptr, nullptr, nullptr, NativeMaterialHints{}, "mesh_base_first");
    require_material_contract(eye_layers.size() == 3
        && eye_layers[1].diffuse_source == "iris.dds"
        && eye_layers[2].diffuse_source == "pupil.dds"
        && eye_layers[1].mask_source == eye_layers[1].diffuse_source
        && eye_layers[2].layer_channel == "a",
        "eye colour lost its exact wrapper, alpha coverage or iris/pupil ordering");
    EntryJob head_job;
    head_job.extension = ".pac";
    head_job.path = "character/model/1_pc/2_phw/head/head/head.pac";
    require_material_contract(head_prefab_components_are_required(head_job),
        "a head lost its declared eye and mouth components");
    head_job.path = "character/model/1_pc/2_phw/armor/upper.pac";
    require_material_contract(!head_prefab_components_are_required(head_job),
        "optional equipment components became required head pieces");
    NativeSubmesh eye_cover;
    eye_cover.name = "CD_PHW_00_Head_00_0028_EyeCover";
    eye_cover.material = "cd_phw_00_head_00_0028_eyecover";
    eye_cover.source_local_submesh_index = 0;
    NativeSubmesh skin;
    skin.name = "CD_PHW_00_Head_00_0028";
    skin.material = "CD_PHW_00_Head_00_0028";
    skin.source_local_submesh_index = 1;
    TextureBinding eye_surface;
    eye_surface.role = "material";
    eye_surface.source_path = "cd_phw_00_eyecovermaterial_0001_sp.dds";
    eye_surface.archive_path = "character/texture/cd_phw_00_eyecovermaterial_0001_sp.dds";
    eye_surface.texture_name = "cd_phw_00_eyecovermaterial_0001_sp.dds";
    eye_surface.material_name = "cd_phw_00_head_00_0028_eyecover";
    eye_surface.material_wrapper_order_authoritative = true;
    eye_surface.material_wrapper_index = 0;
    const std::vector<NativeSubmesh> parts{eye_cover, skin};
    const std::vector<TextureBinding> bindings{eye_surface};
    require_material_contract(
        material_identity_match_score(bindings.front(), skin) == 0,
        "0028 eye-cover response matched the skin wrapper");
    require_material_contract(
        best_binding_for_role(bindings, skin, "material") == nullptr,
        "0028 skin selected the eye-cover response map");
    require_material_contract(
        relevant_bindings_for_mesh(bindings, parts, skin, {}).empty(),
        "0028 skin retained the eye-cover response binding");
    require_material_contract(
        best_binding_for_role(bindings, eye_cover, "material") == &bindings.front(),
        "0028 eye-cover lost its own response map");
}

static void run_cached_material_owner_contract_self_test() {
    NativeSubmesh left;
    left.material = "shared_cloth";
    left.name = "left";
    left.source_local_submesh_index = 0;
    NativeSubmesh right = left;
    right.name = "right";
    right.source_local_submesh_index = 1;
    const std::vector<NativeSubmesh> meshes{left, right};
    TextureBinding shared;
    shared.material_name = "shared_cloth";
    shared.texture_name = "shared_cloth_n.dds";
    shared.source_path = "shared_cloth_n.dds";
    shared.role = "normal";
    shared.material_wrapper_order_authoritative = true;
    shared.material_wrapper_index = 0;
    require_material_contract(!support_binding_rejected_before_scoring(shared, right, "normal", false, nullptr),
        "an exactly shared material lost its support maps");
    TextureBinding foreign_glow = shared;
    foreign_glow.role = "emissive";
    foreign_glow.material_name = "shared_cloth_02_emi";
    require_material_contract(support_binding_rejected_before_scoring(foreign_glow, right, "emissive", false, nullptr),
        "a similar material name leaked another wrapper's glow across the model");
    const std::vector<TextureBinding> bindings(9, shared);
    std::unordered_map<const TextureBinding*, int> owners;
    for (const TextureBinding& binding : bindings) {
        owners.emplace(&binding, binding_owner_submesh_local_index(meshes, binding));
    }
    for (const NativeSubmesh& mesh : meshes) {
        const auto uncached = relevant_bindings_for_mesh(bindings, meshes, mesh, {});
        const auto cached = relevant_bindings_for_mesh(bindings, meshes, mesh, {}, &owners);
        require_material_contract(cached == uncached && cached.size() == bindings.size(),
            "cached ownership changed shared-material bindings");
    }
    std::string bytes;
    for (int value = 0; value < 256; ++value) bytes.push_back(static_cast<char>(value));
    require_material_contract(
        compact_material_ascii_key(bytes) == std::regex_replace(bytes, std::regex("[^a-z0-9]+"), ""),
        "compact material keys changed byte filtering");
}

static void run_shared_mask_wrapper_owner_contract_self_test() {
    NativeSubmesh left;
    left.material = "shared_cloth_mg";
    left.name = "left";
    left.source_model_path = "character/model/shared_cloth.pac";
    left.source_local_submesh_index = 0;
    NativeSubmesh right = left;
    right.name = "right";
    right.source_local_submesh_index = 1;
    const std::vector<NativeSubmesh> meshes{left, right};
    TextureBinding mask;
    mask.material_name = left.material;
    mask.texture_name = "shared_cloth_mg.dds";
    mask.source_path = mask.texture_name;
    mask.archive_path = "character/texture/" + mask.texture_name;
    mask.role = "detail";
    mask.parameter_name = "_detailMaskTexture";
    mask.source_authority = "exact_sidecar";
    mask.sidecar_path = "character/modelproperty/shared_cloth.pac_xml";
    mask.component_scope_id = material_component_scope_id_for_mesh(left);
    mask.material_wrapper_order_authoritative = true;
    mask.material_wrapper_index = 0;
    mask.owner_wrapper_item_id = "left-wrapper";
    mask.material_parameters = {authored_color("_dyeingColorMaskR", "#ff0000ff")};
    for (size_t count : {size_t{2}, size_t{9}}) {
        std::vector<TextureBinding> bindings(count, mask);
        bindings.back().material_wrapper_index = 1;
        bindings.back().owner_wrapper_item_id = "right-wrapper";
        bindings.back().material_parameters = {
            authored_color("_dyeingColorMaskR", "#0000ffff")};
        std::unordered_map<const TextureBinding*, int> owners;
        for (const TextureBinding& binding : bindings) {
            const int owner = binding_owner_submesh_local_index(meshes, binding);
            require_material_contract(owner == binding.material_wrapper_index,
                "shared detail mask erased an exact PAC wrapper owner");
            owners.emplace(&binding, owner);
        }
        for (const auto* cached : {
                 static_cast<const std::unordered_map<const TextureBinding*, int>*>(nullptr),
                 static_cast<const std::unordered_map<const TextureBinding*, int>*>(&owners)}) {
            const auto right_inputs = relevant_bindings_for_mesh(
                bindings, meshes, right, {&bindings.front()}, cached);
            require_material_contract(
                right_inputs.size() == 1 && right_inputs.front() == &bindings.back(),
                "another wrapper's shared mask and dye table leaked into a batch");
            const auto left_inputs = relevant_bindings_for_mesh(
                bindings, meshes, left, {&bindings.back()}, cached);
            require_material_contract(left_inputs.size() == count - 1
                && std::none_of(left_inputs.begin(), left_inputs.end(),
                    [&](const TextureBinding* binding) { return binding == &bindings.back(); }),
                "shared DDS reuse changed exact wrapper parameter ownership");
        }
    }
}

static void run_item_set_components_self_test() {
    EntryJob job;
    job.path = "character/model/primary.pac";
    job.extension = ".pac";
    job.archive_dependency_entries_complete = true;
    job.enabled_prefab_component_paths.push_back(job.path);
    PamtIndex index;
    for (int i = 0; i < 33; ++i) {
        ArchiveEntryRef component;
        component.path = "character/model/piece_" + std::to_string(i) + ".pac";
        component.basename = basename_from_path(component.path);
        component.extension = ".pac";
        index.by_basename[component.basename].push_back(component);
        job.enabled_prefab_component_paths.push_back(component.path);
        job.enabled_prefab_component_paths.push_back(component.path);
        ArchiveEntryRef sidecar;
        sidecar.path = component.path + "_xml";
        sidecar.basename = basename_from_path(sidecar.path);
        sidecar.extension = ".pac_xml";
        sidecar.comp_size = sidecar.orig_size = 1;
        index.by_basename[sidecar.basename].push_back(sidecar);
    }
    const auto components = enabled_prefab_component_refs_for_job(job, index);
    require_material_contract(components.size() == 32
        && components.front().path == "character/model/piece_0.pac"
        && components.back().path == "character/model/piece_31.pac",
        "explicit set pieces were truncated, duplicated or displaced by the primary");
    const auto sidecars = material_sidecar_candidates_for_job(job, index);
    require_material_contract(std::any_of(sidecars.begin(), sidecars.end(), [](const ArchiveEntryRef& ref) {
        return ref.path == "character/model/piece_31.pac_xml";
    }), "the final supported set piece lost its material sidecar");
    require_material_contract(std::none_of(sidecars.begin(), sidecars.end(), [](const ArchiveEntryRef& ref) {
        return ref.path == "character/model/piece_32.pac_xml";
    }), "set material lookup exceeded its component bound");
}

static void run_weapon_sheath_component_self_test() {
    // P5: the sword's scabbard is listed even when no prefab names it, and only
    // when it exists; it is optional, so nothing loads it unless it is enabled.
    EntryJob job;
    job.path = "character/model/1_pc/1_phm/weapon/cd_phm_02_sword_0015.pac";
    job.extension = ".pac";
    job.archive_dependency_entries_complete = true;
    PamtIndex index;
    const auto components_without = prefab_model_component_refs_for_job(job, index);
    require_material_contract(components_without.empty(), "a missing sheath was listed");
    ArchiveEntryRef sheath;
    sheath.path = "character/model/1_pc/1_phm/weapon/cd_phm_02_sword_0015_in.pac";
    sheath.basename = basename_from_path(sheath.path);
    sheath.extension = ".pac";
    index.by_basename[sheath.basename].push_back(sheath);
    ArchiveEntryRef elsewhere = sheath;
    elsewhere.path = "character/model/other/cd_phm_02_sword_0015_in.pac";
    index.by_basename[sheath.basename].push_back(elsewhere);
    const auto components = prefab_model_component_refs_for_job(job, index);
    require_material_contract(components.size() == 1 && components.front().path == sheath.path,
        "the sword's own scabbard beside it was not listed as its component");
    require_material_contract(!prefab_component_enabled_for_job(components.front(), job),
        "the scabbard loaded without being enabled");
    // With the prefab's guess at its limit, the sheath still comes after its
    // eight components, and one the prefab lists already is not listed twice.
    std::vector<ArchiveEntryRef> listed;
    for (int part = 0; part < 8; ++part) {
        ArchiveEntryRef component;
        component.path = "character/model/1_pc/1_phm/weapon/part_" + std::to_string(part) + ".pac";
        listed.push_back(component);
    }
    const auto ordered = with_companions_after(listed, {sheath});
    require_material_contract(ordered.size() == 9 && ordered.front().path == listed.front().path
        && ordered.back().path == sheath.path, "the scabbard took a slot of the prefab's components");
    listed.push_back(sheath);
    require_material_contract(with_companions_after(listed, {sheath}).size() == 9,
        "a scabbard the prefab lists was listed twice");
}

// A `_subNN` PAC is another mesh of the same item with its own sidecar. Its
// submeshes must not be counted against the primary's wrappers, or neither
// file keeps wrapper-order ownership and their colour layers G and B are lost
// (cd_phw_00_hand_0137 with _sub01 drew a white glove).
static void run_sub_component_wrapper_order_self_test() {
    NativeSubmesh primary;
    primary.name = "CD_PHW_00_Hand_0137";
    primary.material = "cd_phw_00_hand_0137_00_01_01";
    primary.source_model_path = "character/model/1_pc/2_phw/armor/5_hand/cd_phw_00_hand_0137.pac";
    primary.source_local_submesh_index = 0;
    NativeSubmesh sub = primary;
    sub.name = "CD_PHW_00_Hand_0137_sub01";
    sub.source_model_path = "character/model/1_pc/2_phw/armor/5_hand/cd_phw_00_hand_0137_sub01.pac";
    const std::vector<NativeSubmesh> meshes{primary, sub};
    for (const NativeSubmesh& mesh : meshes) {
        ArchiveEntryRef sidecar;
        sidecar.path = mesh.source_model_path;
        const std::string marker = "/model/";
        sidecar.path.replace(sidecar.path.find(marker), marker.size(), "/modelproperty/");
        sidecar.path += "_xml";
        sidecar.extension = ".pac_xml";
        const MaterialComponentScope scope = material_component_scope_for_sidecar(sidecar, meshes);
        require_material_contract(
            scope.id == material_component_scope_id_for_mesh(mesh) && !scope.ambiguous,
            "a _subNN sidecar was not scoped to its own model");
        const std::string component_key = material_component_key_from_path(sidecar.path);
        require_material_contract(
            sidecar_scoped_mesh_count(component_key, meshes) == 2,
            "the _subNN name key no longer spans both files; revisit this test");
        require_material_contract(
            sidecar_wrapper_order_mesh_count(scope, component_key, meshes) == 1,
            "a _subNN PAC's submeshes were counted against the other file's wrappers");
    }
    // Without an exact model the name key still decides.
    MaterialComponentScope loose;
    loose.id = "sidecar:character/modelproperty/other.pac_xml#model_property=0";
    require_material_contract(
        sidecar_wrapper_order_mesh_count(
            loose, material_component_key_from_path(primary.source_model_path), meshes) == 2,
        "a sidecar without an exact model lost its name-keyed mesh count");
}

// A wrapper without parameters (SkinnedMeshNoRender) leaves no parameter row
// and no binding. The wrapper table still names it, once.
static void run_parameterless_wrapper_row_self_test() {
    NativePackage package;
    MaterialWrapperDeclaration hidden;
    hidden.material_name = "cd_t0000_socket_0001";
    hidden.shader_family = "SkinnedMeshNoRender";
    hidden.owner_wrapper_item_id = "model-property:0:wrapper:0";
    hidden.material_wrapper_index = 0;
    const std::string scope = "character/model/6_object/object/t0000_socket/cd_t0000_socket_0001.pac#model_property=0";
    record_material_wrapper_row(package, scope, hidden, hidden.shader_family);
    record_material_wrapper_row(package, scope, hidden, hidden.shader_family);
    require_material_contract(
        package.material_wrapper_rows.size() == 1
            && package.material_wrapper_rows[0].shader_family == "SkinnedMeshNoRender"
            && package.material_wrapper_rows[0].parameter_count == 0,
        "a wrapper without parameters was not stated once in the wrapper table");
    require_material_contract(
        package.material_conservation_rows.empty(),
        "a wrapper without parameters made a parameter row");
    const std::string json = native_material_conservation_json(package);
    require_material_contract(
        json.find("\"wrappers\":[{\"component_scope_id\":\"" + scope + "\"") != std::string::npos
            && json.find("\"shader_family\":\"SkinnedMeshNoRender\"") != std::string::npos,
        "the manifest does not state the parameter-less wrapper");
}

// The metal class floor made every texel of a part classed metal draw as
// metal, though its own surface map marks leather straps and cloth as not
// metal. The floor is only for a metal part without a surface map.
static void run_metal_class_floor_self_test() {
    TextureBinding surface;
    surface.source_path = "cache/plate_sp.dds";
    TextureBinding unresolved;
    MaterialLayer plain;
    MaterialLayer layered;
    layered.material_source = "cache/texturelayer_sp.dds";
    require_material_contract(
        !batch_has_surface_map(nullptr, nullptr, {})
            && !batch_has_surface_map(&unresolved, nullptr, {plain})
            && batch_has_surface_map(&surface, nullptr, {})
            && batch_has_surface_map(nullptr, &surface, {})
            && batch_has_surface_map(nullptr, nullptr, {plain, layered}),
        "a batch's own surface map was not recognised");
    require_material_contract(
        metal_class_scalar_floor_applies("metal", false),
        "a metal part without a surface map lost its scalar floor");
    require_material_contract(
        !metal_class_scalar_floor_applies("metal", true),
        "the metal class floor overrode a part's own surface map");
    require_material_contract(
        !metal_class_scalar_floor_applies("cloth", false)
            && !metal_class_scalar_floor_applies("leather", true),
        "the metal class floor reached another class");
}

// Hair was cut at 0.18 whatever its wrapper said. The game's hair shaders cut
// only with the AlphaTest permutation, and scale the texture alpha by byte 1 of
// _hairDyeingProperty first.
static void run_hair_shader_alpha_self_test() {
    const HairAlphaRule opaque = hair_shader_alpha_rule(false, nullptr);
    require_material_contract(!opaque.cutout && opaque.threshold == 0.0f,
        "hair without the AlphaTest permutation was cut out");
    const HairAlphaRule plain = hair_shader_alpha_rule(true, nullptr);
    require_material_contract(plain.cutout && std::abs(plain.threshold - 0.18f) < 1.0e-6f,
        "hair with AlphaTest lost its 0.18 cut");
    MaterialParameterRecord property;
    property.name = "_hairDyeingProperty";
    property.value = "65408";  // roughness byte 0x80, alpha scale 0xFF
    require_material_contract(
        std::abs(hair_shader_alpha_rule(true, &property).threshold - 0.18f) < 1.0e-6f,
        "a full alpha scale moved the hair cutout");
    property.value = "32896";  // alpha scale 0x80: half the alpha, so twice the threshold
    require_material_contract(
        std::abs(hair_shader_alpha_rule(true, &property).threshold - 0.18f * 255.0f / 128.0f) < 1.0e-5f,
        "the alpha scale of _hairDyeingProperty did not reach the hair cutout");
    property.value = "38";  // one byte written: the scale is unset, not zero
    require_material_contract(
        std::abs(hair_shader_alpha_rule(true, &property).threshold - 0.18f) < 1.0e-6f,
        "an unwritten alpha scale discarded the whole hair part");

    // A batch drawn by a hair shader follows its wrapper; a part only named
    // like hair keeps the name guess.
    NativeSubmesh mesh;
    mesh.name = "CD_PHM_00_Hair_Base_0001";
    mesh.material = "CD_PHM_00_Hair_Base_0001";
    TextureBinding base;
    base.role = "base";
    base.texture_name = "phm_00_hair_base_0001.dds";
    base.shader_family = "SkinnedMeshHair";
    base.shader_rule = "hair";
    PackageBatchState batch;
    batch.base = &base;
    batch.bindings = {&base};
    resolve_package_batch_alpha(batch, mesh);
    require_material_contract(!batch.uses_alpha_cutout && batch.alpha_threshold == 0.0f,
        "a hair wrapper without AlphaTest was cut out by its name");
    base.alpha_test_enabled = true;
    resolve_package_batch_alpha(batch, mesh);
    require_material_contract(batch.uses_alpha_cutout && std::abs(batch.alpha_threshold - 0.18f) < 1.0e-6f,
        "a hair wrapper with AlphaTest lost its cutout");
    // Without AlphaTest and without the wrapper's own base texture (missing from
    // the archive, another file standing in) the name guess stays.
    base.alpha_test_enabled = false;
    base.declared_source_missing = true;
    resolve_package_batch_alpha(batch, mesh);
    require_material_contract(batch.uses_alpha_cutout && std::abs(batch.alpha_threshold - 0.18f) < 1.0e-6f,
        "a stand-in for a missing hair texture was drawn whole");
    base.declared_source_missing = false;
    base.shader_family = "SkinnedMeshStandard";
    base.shader_rule = "standard";
    resolve_package_batch_alpha(batch, mesh);
    require_material_contract(batch.uses_alpha_cutout && std::abs(batch.alpha_threshold - 0.18f) < 1.0e-6f,
        "a part only named like hair lost the name-guess cutout");
}

// A strip of quads whose UVs run far past 96, as rope and rigging tile their
// texture. Under the exact canonical PAC layout that is tiling, not a misread
// field; under a guessed layout the range limits still reject it.
static void run_tiled_exact_uv_self_test() {
    NativeSubmesh strip;
    strip.vertex_layout_name = "pac40_uv8_n16";
    const int segments = 200;
    for (int index = 0; index <= segments; ++index) {
        const float along = static_cast<float>(index);
        strip.positions.push_back(Vec3{along * 0.1f, 0.0f, 0.0f});
        strip.positions.push_back(Vec3{along * 0.1f, 0.1f, 0.0f});
        strip.uvs.push_back(Vec2{0.0f, along * 0.9f});
        strip.uvs.push_back(Vec2{1.0f, along * 0.9f});
        strip.normals.push_back(Vec3{0.0f, 0.0f, 1.0f});
        strip.normals.push_back(Vec3{0.0f, 0.0f, 1.0f});
    }
    for (std::uint32_t index = 0; index < static_cast<std::uint32_t>(segments); ++index) {
        const std::uint32_t a = index * 2u;
        for (std::uint32_t corner : {a, a + 1u, a + 2u, a + 1u, a + 3u, a + 2u}) strip.indices.push_back(corner);
    }
    NativeSubmesh guessed = strip;
    evaluate_native_submesh_quality(guessed, false);
    require_material_contract(!guessed.geometry_safe,
        "a guessed layout with a UV range of 180 passed the range limits");
    NativeSubmesh exact = strip;
    evaluate_native_submesh_quality(exact, true);
    require_material_contract(exact.geometry_safe && exact.geometry_quality_score > guessed.geometry_quality_score + 500.0f,
        "the exact canonical layout lost a tiled part to the UV range limits");
    // The same strip read from a zero field: constant UVs must not outscore it.
    NativeSubmesh zero = strip;
    std::fill(zero.uvs.begin(), zero.uvs.end(), Vec2{});
    evaluate_native_submesh_quality(zero, false);
    require_material_contract(exact.geometry_quality_score > zero.geometry_quality_score,
        "a layout that reads every UV as zero outscored the exact layout's tiled UVs");
}

static void run_batch_shader_family_owner_contract_self_test() {
    NativeSubmesh crown;
    crown.name = "CD_PHW_00_Hel_00_0219_Crown";
    crown.material = "cd_phw_00_hel_00_0219_crown";
    crown.source_local_submesh_index = 1;
    TextureBinding veil_base;
    veil_base.role = "base";
    veil_base.source_path = "cd_phw_00_hel_00_0219.dds";
    veil_base.archive_path = "character/texture/cd_phw_00_hel_00_0219.dds";
    veil_base.texture_name = "cd_phw_00_hel_00_0219.dds";
    veil_base.material_name = "cd_phw_00_hel_00_0219";
    veil_base.shader_family = "SkinnedMeshTransparency_Ver2";
    veil_base.shader_rule = "transparency";
    TextureBinding crown_normal;
    crown_normal.role = "normal";
    crown_normal.source_path = "cd_phw_00_hel_00_0219_crown_n.dds";
    crown_normal.archive_path = "character/texture/cd_phw_00_hel_00_0219_crown_n.dds";
    crown_normal.texture_name = "cd_phw_00_hel_00_0219_crown_n.dds";
    crown_normal.material_name = "cd_phw_00_hel_00_0219_crown";
    crown_normal.shader_family = "SkinnedMeshStandard_Ver2";
    crown_normal.shader_rule = "standard";
    const std::vector<const TextureBinding*> bindings{&veil_base, &crown_normal};
    require_material_contract(
        material_identity_match_score(crown_normal, crown) > material_identity_match_score(veil_base, crown),
        "the crown's own material did not outscore the veil's shared base");
    require_material_contract(
        batch_shader_binding(bindings, crown) == &crown_normal,
        "a part took its shader family from a sibling material's shared base");
    TextureBinding unnamed;
    unnamed.role = "base";
    const std::vector<const TextureBinding*> no_family{&unnamed};
    require_material_contract(
        batch_shader_binding(no_family, crown) == &unnamed,
        "a batch without a shader family lost its first binding");
    require_material_contract(
        batch_shader_binding({}, crown) == nullptr,
        "an empty batch found a shader binding");
}

// A DDS header can claim any size; the channel statistics read only what the file holds.
static void run_dds_channel_statistics_bound_self_test() {
    // Unique per run: self-test and self-test-materials may run at the same time.
    const fs::path path = fs::temp_directory_path() / ("cdmw_preview_core_self_test_huge_header_"
        + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + ".dds");
    {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        std::string header(128, static_cast<char>(0));
        header.replace(0, 4, "DDS ");
        auto put_u32 = [&](size_t offset, std::uint32_t value) {
            for (int i = 0; i < 4; ++i) header[offset + i] = static_cast<char>((value >> (8 * i)) & 0xFF);
        };
        put_u32(4, 124);
        // A claimed size no allocation can hold: reading it whole would throw.
        put_u32(12, 0x7FFFFFF0u);  // height
        put_u32(16, 0x7FFFFFF0u);  // width
        put_u32(76, 32);
        put_u32(80, 4);
        header.replace(84, 4, "DXT1");
        out.write(header.data(), static_cast<std::streamsize>(header.size()));
        const unsigned char block[8] = {0x00, 0xF8, 0x00, 0xF8, 0, 0, 0, 0};  // one red block
        out.write(reinterpret_cast<const char*>(block), sizeof(block));
    }
    const DdsChannelStatistics stats = inspect_dds_channel_statistics(path.string());
    std::error_code ignored;
    fs::remove(path, ignored);
    if (!stats.valid || stats.mean_red < 0.9f) {
        throw std::runtime_error("DDS channel statistics did not read a truncated DDS within its file size");
    }
}

static void run_material_contract_self_test() {
    run_dds_channel_statistics_bound_self_test();
    run_material_text_scan_self_test();
    run_tiled_exact_uv_self_test();
    run_item_set_components_self_test();
    run_sub_component_wrapper_order_self_test();
    run_parameterless_wrapper_row_self_test();
    run_metal_class_floor_self_test();
    run_hair_shader_alpha_self_test();
    run_weapon_sheath_component_self_test();
    ArchiveEntryRef wanted_texture;
    wanted_texture.path = "leveldata/proxylod/stone.dds";
    ArchiveEntryRef other_texture;
    other_texture.path = "object/stone.dds";
    const std::vector<ArchiveEntryRef> path_candidates{other_texture, wanted_texture};
    const auto rooted_texture = exact_archive_path_candidate(path_candidates, "/LEVELDATA\\proxylod\\stone.dds");
    if (rooted_texture == nullptr || rooted_texture->path != wanted_texture.path
        || exact_archive_path_candidate(path_candidates, "/missing/stone.dds") != nullptr) {
        throw std::runtime_error("Rooted material texture paths lost exact archive ownership");
    }
    run_pbd_profile_decoding_self_test();
    run_cached_material_owner_contract_self_test();
    run_batch_shader_family_owner_contract_self_test();
    run_shared_mask_wrapper_owner_contract_self_test();
    run_embedded_mesh_owner_contract_self_test();
    run_bounded_material_dependencies_self_test();

    NativeSubmesh head;
    head.name = "head_skin";
    head.material = "head_skin";
    head.source_local_submesh_index = 0;
    NativeSubmesh hand;
    hand.name = "hand_skin";
    hand.material = "hand_skin";
    hand.source_local_submesh_index = 1;
    NativeSubmesh body;
    body.name = "body_skin";
    body.material = "body_skin";
    body.source_local_submesh_index = 2;
    const std::vector<NativeSubmesh> skin_parts{head, hand, body};

    TextureBinding head_surface;
    head_surface.role = "material";
    head_surface.source_path = "head_skin_sp.dds";
    head_surface.texture_name = "head_skin_sp.dds";
    head_surface.material_name = "head_skin";
    TextureBinding body_surface;
    body_surface.role = "material";
    body_surface.source_path = "body_skin_sp.dds";
    body_surface.texture_name = "body_skin_sp.dds";
    body_surface.material_name = "body_skin";
    const std::vector<TextureBinding> skin_bindings{head_surface, body_surface};

    require_material_contract(
        binding_owner_submesh_local_index(skin_parts, skin_bindings[0]) == 0,
        "head response did not resolve to head owner");
    require_material_contract(
        binding_owner_submesh_local_index(skin_parts, skin_bindings[1]) == 2,
        "body response did not resolve to body owner");
    const auto head_bindings = relevant_bindings_for_mesh(skin_bindings, skin_parts, head, {});
    require_material_contract(
        head_bindings.size() == 1 && head_bindings.front() == &skin_bindings[0],
        "cross-part response survived owner filtering");

    run_aliased_wrapper_support_self_test();

    NativeSubmesh shared_left;
    shared_left.name = "shared_left";
    shared_left.material = "shared_skin_m";
    shared_left.source_local_submesh_index = 3;
    NativeSubmesh shared_right;
    shared_right.name = "shared_right";
    shared_right.material = "shared_skin_m";
    shared_right.source_local_submesh_index = 4;
    TextureBinding shared_surface;
    shared_surface.role = "material";
    shared_surface.source_path = "shared_skin_m_sp.dds";
    shared_surface.texture_name = "shared_skin_m_sp.dds";
    shared_surface.material_name = "shared_skin_m";
    shared_surface.material_wrapper_order_authoritative = true;
    shared_surface.material_wrapper_index = 3;
    const std::vector<NativeSubmesh> shared_parts{shared_left, shared_right};
    require_material_contract(
        binding_owner_submesh_local_index(shared_parts, shared_surface) == -1,
        "shared material was assigned to one owner");
    const std::vector<TextureBinding> many_shared_bindings(9, shared_surface);
    const auto right_shared_bindings = relevant_bindings_for_mesh(
        many_shared_bindings,
        shared_parts,
        shared_right,
        {});
    require_material_contract(
        right_shared_bindings.size() == many_shared_bindings.size(),
        "shared material disappeared above the small-binding threshold");

    run_shared_hair_identity_contract_self_test();
    run_head_eye_cover_identity_contract_self_test();

    TextureBinding layer_height;
    layer_height.role = "height";
    layer_height.source_path = "detail_height.dds";
    layer_height.parameter_name = "_detailHeightMaskR";
    layer_height.layer_role = "detail";
    require_material_contract(
        support_binding_rejected_before_scoring(layer_height, body, "height", false, nullptr),
        "detail height was promoted to the global slot");
    TextureBinding authored_height;
    authored_height.role = "height";
    authored_height.source_path = "body_height.dds";
    authored_height.parameter_name = "_heightTexture";
    require_material_contract(
        !support_binding_rejected_before_scoring(authored_height, body, "height", false, nullptr),
        "authored global height was rejected");

    DecodedSurfaceEvidence decoded_metal;
    decoded_metal.decoded = true;
    decoded_metal.metal_coverage = 0.99f;
    MaterialCategoryEvidence skin_evidence;
    skin_evidence.strong_skin = true;
    skin_evidence.strong_nonmetal = true;
    require_material_contract(
        !decoded_surface_promotes_metal(decoded_metal, skin_evidence),
        "dominant packed blue overrode explicit skin evidence");
    MaterialCategoryEvidence metal_evidence;
    metal_evidence.strong_nonmetal = true;
    metal_evidence.cloth = true;
    require_material_contract(
        decoded_surface_promotes_metal(decoded_metal, metal_evidence),
        "incidental nonmetal evidence suppressed a metal-dominant control");

    run_color_blending_palette_contract_self_test();
    run_base_layer_material_companion_contract_self_test();
    run_layer_selector_surface_authority_contract_self_test();
    run_skin_detail_support_contract_self_test();
    run_exact_layer_owner_stack_contract_self_test();
    run_layered_garment_colour_contract_self_test();
    run_cloth_normal_support_contract_self_test();

    // Wave 4A contracts: Skin r=occlusion,g=roughness; whole-surface _materialTexture
    // without layer: prefix; M1 _baseColorTexture role; M2 channel suffix; H1 scratch delta;
    // H2 roughness_authored default preservation; M5 texture shadowing; L1 hex Byte4; M8 DX10 stats.
    require_material_contract(
        packed_channels_for_role("material", "head_sp.dds", "_materialTexture", "skin")
            == "r=occlusion,g=roughness"
            && packed_channels_for_role("material", "hair_sp.dds", "_materialTexture", "hair")
                == "g=roughness"
            && packed_channels_for_role("material", "layer_sp.dds", "_detailMaterialMaskR", "standard_v2")
                == "layer:material_response,g=roughness,b=metalness",
        "packed_channels_for_role skin/hair/whole-surface vs layer-scoped contract failed");

    TextureBinding whole_sp;
    whole_sp.role = "material";
    whole_sp.source_path = "blade_0001_sp.dds";
    whole_sp.archive_path = "character/texture/blade_0001_sp.dds";
    whole_sp.texture_name = "blade_0001_sp.dds";
    whole_sp.parameter_name = "_materialTexture";
    whole_sp.material_name = "blade";
    whole_sp.layer_role = layer_role_from_parameter("_materialTexture", "material");
    whole_sp.packed_channels = packed_channels_for_role("material", whole_sp.texture_name, whole_sp.parameter_name, "standard");
    whole_sp.source_authority = "exact_sidecar";
    NativeSubmesh whole_mesh;
    whole_mesh.name = "blade";
    whole_mesh.material = "blade";
    require_material_contract(
        !support_binding_rejected_before_scoring(whole_sp, whole_mesh, "material", false, nullptr)
            && best_binding_for_role({whole_sp}, whole_mesh, "material") != nullptr
            && promoted_global_material_response(&whole_sp),
        "whole-surface _materialTexture was rejected by layer gate or unpromoted");

    const NativeMaterialHints default_hints = material_hints_for_bindings({&whole_sp});
    require_material_contract(
        !default_hints.roughness_authored && !default_hints.metalness_authored
            && std::abs(default_hints.roughness - 0.45f) < 0.01f,
        "material_hints_for_bindings clobbered default roughness to 0 without scalar parameters");

    require_material_contract(
        layer_role_from_parameter("_baseColorTexture", "base") == "base",
        "_baseColorTexture was misclassified as a layer role");

    require_material_contract(
        layer_channel_from_parameter("_baseColor").empty()
            && layer_channel_from_parameter("_overlayColor").empty()
            && layer_channel_from_parameter("_specular").empty()
            && layer_channel_from_parameter("_alpha").empty()
            && layer_channel_from_parameter("_detailLayer").empty()
            && layer_channel_from_parameter("_grimeMaterialTextureB") == "b",
        "layer_channel_from_parameter misclassified bare ending letters as channels");

    MaterialParameterRecord tex_shadow;
    tex_shadow.kind = "texture";
    tex_shadow.name = "_roughnessTexture";
    tex_shadow.texture_path = "character/texture/r.dds";
    MaterialParameterRecord scalar_rough;
    scalar_rough.kind = "float";
    scalar_rough.name = "_baseRoughness";
    scalar_rough.numeric_value = 0.72f;
    scalar_rough.has_numeric = true;
    require_material_contract(
        std::abs(scalar_parameter_hint({tex_shadow, scalar_rough}, {"roughness"}, 0.0f) - 0.72f) < 0.01f,
        "texture parameter shadowed scalar parameter in find_material_parameter");

    MaterialParameterRecord scratch_param;
    scratch_param.kind = "byte4";
    scratch_param.name = "_scratchMetallic";
    scratch_param.value = "2139062143";
    scratch_param.integer_value = "2139062143";
    scratch_param.has_integer = true;
    MaterialParameterRecord scratch_rough;
    scratch_rough.kind = "byte4";
    scratch_rough.name = "_scratchRoughness";
    scratch_rough.value = "2139062143";
    scratch_rough.integer_value = "2139062143";
    scratch_rough.has_integer = true;
    require_material_contract(
        !material_parameter_has_scalar({scratch_param, scratch_rough}, {"metallic", "metalness"})
            && !material_parameter_has_scalar({scratch_param, scratch_rough}, {"roughness"})
            && scalar_parameter_hint({scratch_param, scratch_rough}, {"metallic", "metalness"}, 0.0f) == 0.0f
            && scalar_parameter_hint({scratch_param, scratch_rough}, {"roughness"}, 0.0f) == 0.0f,
        "_scratchMetallic / _scratchRoughness signed deltas matched whole-surface scalar hints");

    const auto hex_channels = byte4_channels("0x04030201");
    require_material_contract(
        std::abs(hex_channels[0] - (1.0f / 255.0f)) < 0.002f
            && std::abs(hex_channels[3] - (4.0f / 255.0f)) < 0.002f,
        "byte4_channels failed to parse 0x-prefixed hex value");

    // M8: DX10 DXGI_FORMAT_BC1_UNORM (71) stats at offset 148
    const fs::path dx10_dir = fs::absolute(fs::temp_directory_path()).lexically_normal()
        / ("cdmw_dx10_stats_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    fs::create_directories(dx10_dir);
    try {
        std::vector<char> dds_dx10(156, 0);
        std::copy_n("DDS ", 4, dds_dx10.begin());
        dds_dx10[4] = 124;
        dds_dx10[12] = 4;
        dds_dx10[16] = 4;
        std::copy_n("DX10", 4, dds_dx10.begin() + 84);
        dds_dx10[128] = 71;  // DXGI_FORMAT_BC1_UNORM
        // BC1 block at 148: c0=0x001F (pure blue B=31 -> 255), c1=0x001F, indices=0
        dds_dx10[148] = 0x1F;
        dds_dx10[149] = 0x00;
        dds_dx10[150] = 0x1F;
        dds_dx10[151] = 0x00;
        const fs::path dx10_path = dx10_dir / "dx10_sp.dds";
        write_binary(dx10_path, dds_dx10);
        const DdsChannelStatistics dx10_stats = inspect_dds_channel_statistics(dx10_path.generic_string());
        require_material_contract(
            dx10_stats.valid && dx10_stats.blue_coverage > 0.9f,
            "inspect_dds_channel_statistics skipped DX10 BC1_UNORM DDS");
    } catch (...) {
        std::error_code ignored;
        fs::remove_all(dx10_dir, ignored);
        throw;
    }
    std::error_code ignored;
    fs::remove_all(dx10_dir, ignored);
}
