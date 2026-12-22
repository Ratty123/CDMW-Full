using System.Buffers.Binary;
using System.Text;

namespace Cdmw.FullArchive.Tests;

internal sealed class SyntheticArchiveFixture : IAsyncDisposable
{
    private SyntheticArchiveFixture(string root)
    {
        Root = root;
        Pamt = Path.Combine(root, "base", "0.pamt");
        Paz = Path.Combine(root, "base", "0.paz");
        Pathc = Path.Combine(root, "meta", "0.pathc");
        OutputRoot = root + "-output";
    }

    public string Root { get; }
    public string Pamt { get; }
    public string Paz { get; }
    public string Pathc { get; }
    public string OutputRoot { get; }

    public static async Task<SyntheticArchiveFixture> CreateAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-tests-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        Directory.CreateDirectory(Path.GetDirectoryName(fixture.Pamt)!);
        Directory.CreateDirectory(Path.GetDirectoryName(fixture.Pathc)!);
        var plainText = Encoding.UTF8.GetBytes("Hello Crimson\nline 2");
        var materialText = Encoding.UTF8.GetBytes("material alpha");
        var materialLz4 = EncodeLz4Literal(materialText);
        var binary = new byte[] { 0, 1, 2, 3, 4, 5, 0xFF };
        var (partialDds, pathc) = BuildPartialDds();
        var payloads = new[] { plainText, materialLz4, binary, partialDds };
        await using (var stream = new FileStream(fixture.Paz, FileMode.CreateNew, FileAccess.Write, FileShare.None, 4096, FileOptions.Asynchronous))
        {
            foreach (var payload in payloads) await stream.WriteAsync(payload).ConfigureAwait(false);
            await stream.FlushAsync().ConfigureAwait(false);
            stream.Flush(flushToDisk: true);
        }
        var entries = new[]
        {
            new EntrySpec("text/hello.txt", 0u, (uint)plainText.Length, (uint)plainText.Length, 0),
            new EntrySpec("materials/sample.material", (uint)plainText.Length, (uint)materialLz4.Length, (uint)materialText.Length, 2),
            new EntrySpec("binary/blob.bin", (uint)(plainText.Length + materialLz4.Length), (uint)binary.Length, (uint)binary.Length, 0),
            new EntrySpec(
                "texture/test.dds",
                (uint)(plainText.Length + materialLz4.Length + binary.Length),
                (uint)partialDds.Length,
                0x88,
                1),
        };
        await File.WriteAllBytesAsync(fixture.Pamt, BuildPamt(entries)).ConfigureAwait(false);
        await File.WriteAllBytesAsync(fixture.Pathc, pathc).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateAssociatedAssetsAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-associations-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        Directory.CreateDirectory(Path.GetDirectoryName(fixture.Pamt)!);

        // Put the first reference across the old arbitrary 4,096-character scan boundary.
        var minifiedPrefix = string.Concat(Enumerable.Repeat("<a/>", 1011)) + "  ";
        var payloads = new (string Path, byte[] Bytes)[]
        {
            (
                "character/model/hero.pac",
                Encoding.ASCII.GetBytes("PAC\0cd_hero_embedded\0")),
            ("character/model/hero_underwear.pac", [0x50, 0x41, 0x43, 0x00, 0x02]),
            (
                "character/modelproperty/hero.pac_xml",
                Encoding.UTF8.GetBytes(
                    minifiedPrefix
                    + "<material><texture path=\"character/texture/hero_body_d.dds\" />"
                    + "<texture path=\"character/texture/hero_body_n.dds\" />"
                    + "<texture path=\"character/texture/hero_response_sp.dds\" />"
                    + "<physics path=\"character/physics/hero.hkx\" /></material>")),
            ("character/texture/hero_body_d.dds", "DDS synthetic diffuse"u8.ToArray()),
            ("character/texture/hero_body.dds", "DDS synthetic normal sibling base"u8.ToArray()),
            ("character/texture/hero_body_n.dds", "DDS synthetic normal"u8.ToArray()),
            ("character/texture/cd_hero_embedded.dds", "DDS synthetic embedded material"u8.ToArray()),
            ("character/texture/hero_response.dds", "DDS synthetic response base"u8.ToArray()),
            ("character/texture/hero_response_sp.dds", "DDS synthetic response"u8.ToArray()),
            ("character/texture/hero_fallback.dds", "DDS synthetic fallback"u8.ToArray()),
            ("character/physics/hero.hkx", [0x48, 0x4B, 0x58, 0x00]),
            ("character/model/hero.meshinfo", Encoding.UTF8.GetBytes("mesh metadata")),
            (
                "character/model/hero.prefab",
                Encoding.UTF8.GetBytes(
                    "character/model/hero.pacB\0"
                    + "character/model/hero_underwear.pacN\0"
                    + "character/texture/hero_fallback.ddsQ\0"
                    + "character/model/not_a_reference.HS\0")),
            ("character/identityskeleton.pab", Encoding.UTF8.GetBytes("identity skeleton")),
            (
                "character/model/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pac",
                Encoding.ASCII.GetBytes("PAC\0damian head\0")),
            ("character/prefab/1_pc/02_phw/head/head/cd_phw_00_head_00_0111.prefab",
                Encoding.UTF8.GetBytes("character/model/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pac\0"
                    + "character/model/1_pc/2_phw/head/eye/head_companion_eye.pac\0")),
            ("character/model/1_pc/2_phw/head/eye/head_companion_eye.pac", "PAC eye"u8.ToArray()),
            ("character/model/1_pc/2_phw/head/eye/head_companion_eye.pac_xml",
                "<Material Texture=\"character/texture/head_companion_eye.dds\"/>"u8.ToArray()),
            ("character/texture/head_companion_eye.dds", "DDS eye"u8.ToArray()),
            (
                "character/prefab/1_pc/02_phw/head/head/cd_phw_00_head_00_0111.prefabdata_xml",
                Encoding.UTF8.GetBytes(
                    "<HeadPrefabData>"
                    + "<SkeletonVariationName FileName=\"1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pabc\"/>"
                    + "<MorphTargetSet FileName=\"1_pc/2_phw/phw_damian.pamt\"/>"
                    + "</HeadPrefabData>")),
            (
                "character/binary/skeletonvariation/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pabc",
                Encoding.ASCII.GetBytes("PABC synthetic")),
            ("character/model/1_pc/2_phw/phw_damian.pamt", Encoding.ASCII.GetBytes("PAMT synthetic")),
            ("character/model/1_pc/2_phw/phw_01.pab", Encoding.ASCII.GetBytes("PAB synthetic")),
            ("character/model/1_pc/1_phm/phm_01.pab", Encoding.ASCII.GetBytes("PAB male synthetic")),
            ("character/model/1_pc/9_pgm/head/head/cd_pgm_00_head_00_0004.pac", Encoding.ASCII.GetBytes("PAC shared rig head")),
            ("character/prefab/1_pc/09_pgm/head/head/cd_pgm_00_head_00_0004.prefabdata_xml",
                Encoding.UTF8.GetBytes("<HeadPrefabData><MorphTargetSet FileName=\"1_pc/1_phm/phm_01.pamt\"/></HeadPrefabData>")),
            ("character/model/1_pc/1_phm/phm_01.pamt", Encoding.ASCII.GetBytes("PAMT male synthetic")),
            // These heads name only their facial variation. Their family's body
            // descriptor supplies a shared rig from a different player family.
            ("character/model/1_pc/8_pdw/head/head/cd_pdw_00_head_00_0005.pac", "PAC dwarf head"u8.ToArray()),
            ("character/prefab/1_pc/08_pdw/head/head/cd_pdw_00_head_00_0005.prefabdata_xml",
                "<HeadPrefabData><SkeletonVariationName FileName=\"1_pc/8_pdw/head/head/cd_pdw_00_head_00_0005.pabc\"/></HeadPrefabData>"u8.ToArray()),
            ("character/binary/skeletonvariation/1_pc/8_pdw/head/head/cd_pdw_00_head_00_0005.pabc", "PABC dwarf face"u8.ToArray()),
            ("character/prefab/1_pc/08_pdw/nude/cd_pdw_00_nude_00_0001.prefabdata_xml",
                "<BodyPrefabData><SkeletonName FileName=\"1_pc/2_phw/phw_01.pab\"/><SkeletonVariationName FileName=\"unrelated/body.pabc\"/></BodyPrefabData>"u8.ToArray()),
            ("unrelated/body.pabc", "PABC unrelated body shape"u8.ToArray()),
            ("character/model/1_pc/9_pgm/head/head/cd_pgm_00_head_00_4001.pac", "PAC goblin head"u8.ToArray()),
            ("character/prefab/1_pc/09_pgm/head/head/cd_pgm_00_head_00_4001.prefabdata_xml",
                "<HeadPrefabData><SkeletonVariationName FileName=\"1_pc/9_pgm/head/head/cd_pgm_00_head_00_0001.pabc\"/></HeadPrefabData>"u8.ToArray()),
            ("character/binary/skeletonvariation/1_pc/9_pgm/head/head/cd_pgm_00_head_00_0001.pabc", "PABC goblin face"u8.ToArray()),
            ("character/prefab/1_pc/09_pgm/nude/cd_pgm_00_nude_00_0001.prefabdata_xml",
                "<BodyPrefabData><SkeletonName FileName=\"1_pc/1_phm/phm_01.pab\"/></BodyPrefabData>"u8.ToArray()),
            ("character/prefab/2_mon/other/cd_pdw_00_nude_00_0001.prefabdata_xml",
                "<BodyPrefabData><SkeletonName FileName=\"unrelated/monster.pab\"/></BodyPrefabData>"u8.ToArray()),
            ("unrelated/monster.pab", "PAB unrelated creature"u8.ToArray()),
            ("character/model/2_mon/cd_m0001_00_twofeet/cd_m0001_00_giantent/cd_m0001_00_giantent_0002.pac", "PAC creature body"u8.ToArray()),
            ("character/prefab/2_mon/cd_m0001_00_twofeet/cd_m0001_00_giantent/cd_m0001_00_giantent_nude_0002.prefabdata_xml",
                "<BodyPrefabData><SkeletonName FileName=\"1_pc/1_phm/phm_01.pab\"/></BodyPrefabData>"u8.ToArray()),
            ("character/model/2_mon/cd_m0001_02_phw/armor_south/cd_m0001_00_so_phw_ub_22002.pac", Encoding.ASCII.GetBytes("PAC NPC female armor")),
            ("character/model/2_mon/cd_m0001_01_phm/armor_south/cd_m0001_00_so_phm_ub_22002.pac", Encoding.ASCII.GetBytes("PAC NPC male armor")),
            ("character/model/not_a_reference.H", Encoding.UTF8.GetBytes("not a preview dependency")),
            ("unrelated/other.dds", "DDS unrelated"u8.ToArray()),
        };

        var entries = new List<EntrySpec>(payloads.Length);
        uint offset = 0;
        await using (var stream = new FileStream(fixture.Paz, FileMode.CreateNew, FileAccess.Write, FileShare.None, 4096, FileOptions.Asynchronous))
        {
            foreach (var payload in payloads)
            {
                await stream.WriteAsync(payload.Bytes).ConfigureAwait(false);
                entries.Add(new EntrySpec(
                    payload.Path,
                    offset,
                    checked((uint)payload.Bytes.Length),
                    checked((uint)payload.Bytes.Length),
                    0));
                offset = checked(offset + (uint)payload.Bytes.Length);
            }
            await stream.FlushAsync().ConfigureAwait(false);
            stream.Flush(flushToDisk: true);
        }
        await File.WriteAllBytesAsync(fixture.Pamt, BuildPamt(entries)).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateMaterialDependenciesAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-materials-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        await BuildPackageAsync(root, "0009",
        [
            ("object/model/fence.pam", "PAR synthetic geometry"u8.ToArray()),
            ("object/model/fence.pami", Encoding.UTF8.GetBytes(
                "<StaticMeshInstance><StaticMesh Path=\"object/model/fence.pam\"/>"
                + "<MaterialParameterTexture Value=\"object/texture/stone_colour.dds\"/>"
                + "<Material Path=\"materials/shared.material\"/></StaticMeshInstance>")),
            ("materials/shared.material", Encoding.UTF8.GetBytes(
                "<Material><Texture Path=\"object/texture/stone_normal.dds\"/>"
                + "<Include Path=\"materials/detail.app_xml\"/></Material>")),
            ("materials/detail.app_xml", Encoding.Unicode.GetBytes(
                "<Material><Texture Path=\"object/texture/stone_detail.dds\"/>"
                + "<Include Path=\"materials/shared.material\"/></Material>")),
            ("unrelated/hidden.dds", "DDS unreferenced"u8.ToArray()),
        ]).ConfigureAwait(false);
        await BuildPackageAsync(root, "0010",
        [
            ("object/texture/stone_colour.dds", "DDS unrelated/hidden.dds"u8.ToArray()),
            ("object/texture/stone_normal.dds", "DDS normal"u8.ToArray()),
            ("object/texture/stone_detail.dds", "DDS detail"u8.ToArray()),
        ]).ConfigureAwait(false);
        return fixture;
    }

    /// <summary>
    /// NPC equipment that ships no PAB, the player rigs it is worn on, and the
    /// player families' body descriptors that name those rigs (as the game spells
    /// them, in capitals for some families).
    /// </summary>
    public static async Task<SyntheticArchiveFixture> CreateNpcArmourRigsAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-npc-rigs-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        static byte[] Nude(string rig) => Encoding.UTF8.GetBytes($"<BodyPrefabData><SkeletonName FileName=\"{rig}\"/></BodyPrefabData>");
        await BuildPackageAsync(root, "0009",
        [
            ("character/model/3_npc/1_nhm/armor_south/9_upperbody/cd_nhm_00_so_ub_10335.pac", "PAC human NPC"u8.ToArray()),
            ("character/model/3_npc/5_nom/armor_south/9_upperbody/cd_nom_00_so_ub_00001.pac", "PAC orc NPC"u8.ToArray()),
            ("character/model/3_npc/8_ndw/armor_south/9_upperbody/cd_ndw_00_so_ub_00001.pac", "PAC dwarf woman NPC"u8.ToArray()),
            ("character/model/3_npc/15_ntw/armor_south/9_upperbody/cd_ntw_00_so_ub_10001.pac", "PAC tall woman NPC"u8.ToArray()),
            ("character/model/3_npc/18_ndem/armor_south/9_upperbody/cd_ndem_00_so_ub_20003.pac", "PAC demon NPC"u8.ToArray()),
            ("character/model/3_npc/3_nxx/armor_south/9_upperbody/cd_nxx_00_so_ub_00001.pac", "PAC unknown NPC family"u8.ToArray()),
            ("character/identityskeleton.pab", "PAB identity"u8.ToArray()),
            ("character/model/1_pc/1_phm/phm_01.pab", "PAB human male"u8.ToArray()),
            ("character/model/1_pc/2_phw/phw_01.pab", "PAB human female"u8.ToArray()),
            ("character/model/1_pc/19_ppdm/ppdm_01.pab", "PAB demon"u8.ToArray()),
            ("character/prefab/1_pc/01_phm/nude/phm_00_nude_00_0001.prefabdata_xml", Nude("1_pc/1_phm/PHM_01.pab")),
            ("character/prefab/1_pc/02_phw/nude/phw_00_nude_00_0001.prefabdata_xml", Nude("1_pc/2_phw/PHW_01.pab")),
            ("character/prefab/1_pc/05_pom/nude/pom_00_nude_00_0001.prefabdata_xml", Nude("1_pc/1_phm/PHM_01.pab")),
            ("character/prefab/1_pc/08_pdw/nude/cd_pdw_00_nude_00_0001.prefabdata_xml", Nude("1_pc/2_phw/phw_01.pab")),
        ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateBossOutfitRigAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-boss-rig-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        const string boss = "2_mon/cd_m0001_00_twofeet/cd_m0001_00_duke/cd_m0001_00_duke";
        const string other = "2_mon/cd_m0001_00_twofeet/cd_m0001_00_witch/cd_m0001_00_witch";
        const string fairy = "2_mon/cd_m0001_00_twofeet/cd_m0001_00_fairy/cd_m0001_00_fairy";
        static byte[] Nude(string rig, string body) => Encoding.UTF8.GetBytes(
            $"<BodyPrefabData><SkeletonName FileName=\"{rig}\"/><Mesh FileName=\"{body}\"/></BodyPrefabData>");
        await BuildPackageAsync(root, "0009",
        [
            ($"character/model/{boss}_cloak_0001_sub01.pac", "PAC boss belt"u8.ToArray()),
            ($"character/model/{boss}_nude_0001.pac", "PAC boss body"u8.ToArray()),
            ($"character/model/{other}_cloak_0001.pac", "PAC witch cloak"u8.ToArray()),
            ($"character/model/{fairy}_cloak_0001.pac", "PAC fairy cloak"u8.ToArray()),
            ($"character/model/{fairy}.pab", "PAB fairy"u8.ToArray()),
            ($"character/prefab/{fairy}_nude_0001.prefabdata_xml", Nude("1_pc/1_phm/PHM_01.pab", $"character/model/{fairy}_nude_0001.pac")),
            ("character/identityskeleton.pab", "PAB identity"u8.ToArray()),
            ("character/model/1_pc/1_phm/phm_01.pab", "PAB human male"u8.ToArray()),
            ("character/model/1_pc/2_phw/phw_01.pab", "PAB human female"u8.ToArray()),
            ($"character/prefab/{boss}_nude_0001.prefabdata_xml", Nude("1_pc/1_phm/PHM_01.pab", $"character/model/{boss}_nude_0001.pac")),
        ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateOpaquePayloadsAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-opaque-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        // Payload bytes that happen to read as more file names than a reference scan keeps.
        var noise = Encoding.ASCII.GetBytes(string.Join(' ', Enumerable.Range(0, 20000).Select(static index => $"n{index}.dds")));
        await BuildPackageAsync(root, "0009",
        [
            ("ui/texture/fog.dds", [.. "DDS "u8, .. noise]),
            ("ui/texture/fog.xml", "<Texture Path=\"ui/texture/fog.dds\"/>"u8.ToArray()),
            ("sound/windows/voice.wem", [.. "RIFF"u8, .. noise]),
            ("sound/windows/.vce_meta", "meta"u8.ToArray()),
        ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateAnimationReferencesAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-animation-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        static byte[] Framed(string value) => [(byte)(value.Length + 1), .. Encoding.ASCII.GetBytes(value), 0];
        // 98 characters frame with length byte 'c', which a path scan would swallow.
        var longSubChart = "loweraction/" + new string('x', 86);
        await BuildPackageAsync(root, "0009",
        [
            ("actionchart/bin__/upperaction/basic_upper.paac",
                [.. Framed("1_pc/1_phm/idle.paa"), .. Framed("loweraction/2_mon/default_fist_lower"),
                 .. Framed(longSubChart), .. Framed("baseseq/fx/dark"), .. Framed("RHand_Socket"),
                 .. Framed("loweraction/never/installed")]),
            ("actionchart/bin__/loweraction/2_mon/default_fist_lower.paac", "chart"u8.ToArray()),
            ("actionchart/bin__/" + longSubChart + ".paac", "chart"u8.ToArray()),
            ("sequencer/baseseq/fx/dark.paseq", "sequence"u8.ToArray()),
            ("character/motion/1_pc/1_phm/idle.paa", "PAR clip"u8.ToArray()),
            ("character/motion/motion_lod__/1_pc/1_phm/idle_lod.paa", "PAR lod"u8.ToArray()),
            ("character/motion/motion_lod__/1_pc/1_phm/unrelated_lod.paa", "PAR lod"u8.ToArray()),
            ("tree/impostor/bush_alder_01.imp", "IMP "u8.ToArray()),
            ("tree/impostor/bush_alder_01_impostor_color.dds", "DDS color"u8.ToArray()),
            ("tree/impostor/bush_alder_01_impostor_depth.dds", "DDS depth"u8.ToArray()),
            ("tree/impostor/bush_alder_02_impostor_color.dds", "DDS other"u8.ToArray()),
        ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreatePbdMaterialsAsync(bool malformed = false, bool excessive = false)
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-pbd-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        await BuildPackageAsync(root, "0009",
        [
            ("character/model/dress.pac", "PAR synthetic geometry"u8.ToArray()),
            ("character/modelproperty/dress.pac_xml", Encoding.Unicode.GetBytes(
                "<SkinnedMeshPropertyCommon/><ModelPropertyList><ModelProperty Index=\"0\">"
                + "<SkinnedMeshProperty _pbdSimulationMaterialName=\"Lower_Leather\"/>"
                + "<!-- <SkinnedMeshProperty _pbdSimulationMaterialName=\"Unrelated\"/> -->"
                + (malformed ? "<" : "</ModelProperty></ModelPropertyList>"))),
            ("unrelated/Lower_Physics.xml", "<WrongProfile/>"u8.ToArray()),
            ("unrelated/pbdconfig.xml", "<WrongConfig/>"u8.ToArray()),
        ]).ConfigureAwait(false);
        await BuildPackageAsync(root, "0010",
        [
            ("character/descriptors/pbd/pbdconfig.xml", Encoding.UTF8.GetBytes(
                "<PbdConfig><Material Name=\"Lower_Leather\" Filename=\"Material/Armor/Lower_Physics.xml\"/>"
                + "<Material Name=\"Attached_Test\" Filename=\"Material/Extra.xml\"/>"
                + "<Material Name=\"Unrelated\" Filename=\"Material/Unrelated.xml\"/>"
                + "<!-- <Material Name=\"Lower_Leather\" Filename=\"Material/Comment.xml\"/> -->"
                + (excessive ? string.Concat(Enumerable.Range(0, 4096).Select(index =>
                    $"<Material Name=\"Other{index}\" Filename=\"Material/Other{index}.xml\"/>")) : "")
                + "</PbdConfig>")),
        ]).ConfigureAwait(false);
        await BuildPackageAsync(root, "0011",
        [
            ("character/descriptors/pbd/Material/Armor/Lower_Physics.xml", Encoding.UTF8.GetBytes(
                "<SimulationParameters><Gravity>-3.5</Gravity><IsCloak>0</IsCloak>"
                + "<Include Path=\"character/descriptors/pbd/support/shared.xml\"/></SimulationParameters>")),
            ("character/descriptors/pbd/support/shared.xml", Encoding.UTF8.GetBytes(
                "<Property _pbdSimulationMaterialName=\"Attached_Test\"/>")),
            ("character/descriptors/pbd/Material/Extra.xml", "<SimulationParameters/>"u8.ToArray()),
            ("character/descriptors/pbd/Material/Unrelated.xml", "<SimulationParameters/>"u8.ToArray()),
            ("character/descriptors/pbd/Material/Comment.xml", "<SimulationParameters/>"u8.ToArray()),
        ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateMaterialChainAsync(int length)
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-material-chain-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        var payloads = new List<(string Path, byte[] Bytes)>();
        for (var index = 0; index < length; index++)
        {
            var target = index + 1 < length ? $"materials/link{index + 1:D4}.material" : "texture/final.dds";
            payloads.Add(($"materials/link{index:D4}.material", Encoding.UTF8.GetBytes($"<Include Path=\"{target}\"/>")));
        }
        payloads.Add(("texture/final.dds", "DDS final"u8.ToArray()));
        await BuildPackageAsync(root, "0009", payloads).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateNameIndexAsync()
    {
        const uint exactModelHash = 0x1D586E71;
        const uint relatedModelHash = 0xC4FFA63D;
        const string localizationId = "12345678";
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-names-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);

        var itemInfo = BuildItemInfo(
            itemId: 1234,
            internalName: "Item_Marni_Laser_Helm",
            localizationId,
            exactModelHash,
            relatedModelHash)
            // A second item that shares the helm's name tokens but references no
            // model. Its row holds zero bytes, as every real row does; nothing may
            // read that as a StringInfo key and give it the helm's models.
            .Concat(BuildItemInfo(
                itemId: 1235,
                internalName: "Item_Marni_Laser_Boots",
                "12345679",
                0x77777777,
                0x88888888))
            .ToArray();
        var stringInfo = BuildStringInfo("Icon_Prefab_cd_marni_laser_hel_0001");
        var localization = BuildLocalization(localizationId, "Synthetic Blade")
            .Concat(BuildLocalization("12345679", "Synthetic Boots"))
            .ToArray();

        await BuildPackageAsync(
            root,
            "0008",
            [
                ("gamedata/binary__/client/bin/iteminfo.pabgb", itemInfo),
                ("gamedata/binary__/client/bin/stringinfo.pabgb", stringInfo),
            ]).ConfigureAwait(false);
        await BuildPackageAsync(
            root,
            "0009",
            [
                ("character/model/cd_test_01_sword.pac", new byte[] { 0x50, 0x41, 0x43, 0x00 }),
                ("character/model/cd_marni_laser_hel_0001_index01.pac", new byte[] { 0x50, 0x41, 0x43, 0x01 }),
                (
                    "character/bin__/prefab/cd_marni_laser_hel_0001.prefab",
                    Encoding.UTF8.GetBytes("character/model/cd_shared_armor_0002.pac\0")),
                ("character/model/cd_shared_armor_0002.pac", new byte[] { 0x50, 0x41, 0x43, 0x02 }),
                ("ui/itemicon/itemicon_prefab_cd_marni_laser_hel_0001_n.dds", new byte[] { 0x44, 0x44, 0x53, 0x20 }),
            ]).ConfigureAwait(false);
        await BuildPackageAsync(
            root,
            "0020",
            [("gamedata/stringtable/binary__/localizationstring_eng.paloc", localization)]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateCurrentItemNamesAsync(byte[]? currentEnglish = null, bool compactDlc = false, bool explicitIcons = false, bool borrowedSheath = false)
    {
        var fixture = await CreateNameIndexAsync().ConfigureAwait(false);
        const string tableRoot = "gamedata/binarystaticinfo__/bin/";
        const string locRoot = "gamedata/stringtable/binary__/";
        const uint prefabHash = 0xC4FFA63D; // cd_marni_laser_hel_0001
        byte[] Row(uint id, string name, string key, bool linked)
        {
            using var output = new MemoryStream();
            if (!compactDlc) WriteUInt32(output, id);
            WriteUInt32(output, (uint)name.Length);
            output.Write(Encoding.ASCII.GetBytes(name));
            if (compactDlc) WriteUInt32(output, id);
            output.WriteByte(0);
            WriteUInt32(output, 1);
            WriteUInt32(output, 0);
            output.Write([7, 0x70, 0, 0, 0]);
            WriteUInt32(output, id);
            WriteUInt32(output, (uint)key.Length);
            output.Write(Encoding.ASCII.GetBytes(key));
            output.Write(new byte[64]); // current rows do not require the old prefab-list marker
            if (linked) WriteUInt32(output, prefabHash);
            if (explicitIcons && id == 1236)
            {
                WriteUInt32(output, 0x9703EB02); // ItemIcon_Prefab_gimmick_test_sail
                WriteUInt32(output, 0xC87F5991); // cd_t9999_empty
            }
            if (borrowedSheath && id == 1236)
            {
                WriteUInt32(output, 0xA302C4A3); // cd_phm_01_sword_0109_l
                WriteUInt32(output, 0xDB160642); // cd_phm_01_sword_0168_l_in_index01
            }
            return output.ToArray();
        }
        var rows = new[]
        {
            Row(1234, "Current_Cloth_Helm", "12345678", true),
            Row(1235, "Another_Cloth_Helm", "12345679", true),
            Row(1236, "LightSaber_TwoHandSword", "12345680", false),
        };
        using var body = new MemoryStream();
        using var header = new MemoryStream();
        WriteUInt16(header, (ushort)rows.Length);
        for (var index = 0; index < rows.Length; index++)
        {
            WriteUInt32(header, (uint)(1234 + index));
            WriteUInt32(header, (uint)body.Length);
            body.Write(rows[index]);
        }
        using var strings = new MemoryStream();
        using var stringHeader = new MemoryStream();
        var stringRows = new List<(uint Key, string Text)> { (prefabHash, "cd_marni_laser_hel_0001") };
        if (explicitIcons) stringRows.AddRange([(0x9703EB02, "ItemIcon_Prefab_gimmick_test_sail"), (0xC87F5991, "cd_t9999_empty")]);
        if (borrowedSheath) stringRows.AddRange([(0xA302C4A3, "cd_phm_01_sword_0109_l"), (0xDB160642, "cd_phm_01_sword_0168_l_in_index01")]);
        WriteUInt16(stringHeader, (ushort)stringRows.Count);
        foreach (var (key, text) in stringRows)
        {
            WriteUInt32(stringHeader, key);
            WriteUInt32(stringHeader, (uint)strings.Length);
            if (compactDlc) strings.Write(new byte[4]);
            WriteUInt32(strings, key);
            strings.Write(new byte[compactDlc ? 1 : 5]);
            WriteUInt32(strings, (uint)text.Length);
            strings.Write(Encoding.ASCII.GetBytes(text));
        }
        var tables = new (string Path, byte[] Bytes)[]
        {
            (tableRoot + "iteminfo.staticinfobody", body.ToArray()),
            (tableRoot + "iteminfo.staticinfoheader", header.ToArray()),
            (tableRoot + "stringinfo.staticinfobody", strings.ToArray()),
            (tableRoot + "stringinfo.staticinfoheader", stringHeader.ToArray()),
        };
        if (explicitIcons) tables = tables.Concat(new (string Path, byte[] Bytes)[]
        {
            ("ui/texture/icon/itemicon_prefab_gimmick_test_sail.dds", "DDS owned sail icon"u8.ToArray()),
            ("ui/texture/icon/itemicon_prefab_cd_t9999_empty.dds", "DDS placeholder"u8.ToArray()),
            ("object/gimmick_test_sail.prefab", "/object/gimmick_test_sail_child.prefab\0"u8.ToArray()),
            ("object/bin__/gimmick_test_sail_child.prefab", "object/test_sail_mesh.pac\0object/test_sail_instance.pami\0object/gimmick_test_sail.prefab\0"u8.ToArray()),
            ("object/test_sail_instance.pami", "object/test_sail_lod.pamlod\0"u8.ToArray()),
            ("object/test_sail_instance.pam", "PAM unrelated prefix collision"u8.ToArray()),
            ("object/test_sail_lod.pamlod", "PAMLOD owned sail mesh"u8.ToArray()),
            ("object/cd_t9999_empty.prefab", []),
            ("object/test_sail_mesh.pac", "PAC owned sail mesh"u8.ToArray()),
        }).ToArray();
        if (borrowedSheath) tables = tables.Concat(new (string Path, byte[] Bytes)[]
        {
            ("character/prefab/1_pc/01_phm/weapon/01_onehandweapon/cd_phm_01_sword_0109_l.prefab", "character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0109.pac\0"u8.ToArray()),
            ("character/prefab/1_pc/01_phm/weapon/01_onehandweapon/cd_phm_01_sword_0168_l_in_index01.prefab", "character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0168_in.pac\0"u8.ToArray()),
            ("character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0109.pac", "PAC 0109"u8.ToArray()),
            ("character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0168_in.pac", "PAC 0168 sheath"u8.ToArray()),
            ("character/model/1_pc/1_phm/weapon/1_onehandweapon/cd_phm_01_sword_0168.pac", "PAC 0168 other sword"u8.ToArray()),
            ("ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0109.dds", "DDS 0109 icon"u8.ToArray()),
            ("ui/texture/icon/itemicon_prefab_cd_phm_01_sword_0168.dds", "DDS 0168 icon"u8.ToArray()),
        }).ToArray();
        File.Delete(Path.Combine(fixture.Root, "0008", "0.pamt"));
        File.Delete(Path.Combine(fixture.Root, "0008", "0.paz"));
        await BuildPackageAsync(fixture.Root, "0008", tables).ConfigureAwait(false);
        foreach (var (package, name) in new[] { ("0036", "Current Blade"), ("0038", "Shadowed Blade") })
        {
            await BuildPackageAsync(fixture.Root, package, tables.Concat(new[]
            {
                (locRoot + "eng/item.paloc", package == "0036" && currentEnglish is not null
                    ? currentEnglish
                    : BuildLocalization("12345678", name).Concat(BuildLocalization("12345679", "Blade")).ToArray()),
                (locRoot + "ara/item.paloc", BuildLocalization("12345678", "سيف الاختبار")),
            }).ToArray()).ConfigureAwait(false);
        }
        await BuildPackageAsync(fixture.Root, "0037", new[]
        {
            ("gamedata/binary__/client/bin/iteminfo.pabgb", rows[0]),
            (locRoot + "localizationstring_eng.paloc", BuildLocalization("12345678", "Obsolete Blade")),
        }).ConfigureAwait(false);
        var mounts = new[] { "0036", "0038", "0037", "0008", "0009", "0020" };
        using var mountBody = new MemoryStream();
        for (var index = 0; index < mounts.Length; index++)
        {
            WriteUInt32(mountBody, 0x7FFF00);
            WriteUInt32(mountBody, (uint)(index * 5));
            WriteUInt32(mountBody, 0);
        }
        WriteUInt32(mountBody, (uint)(mounts.Length * 5));
        foreach (var name in mounts) mountBody.Write(Encoding.ASCII.GetBytes(name + "\0"));
        var mountBytes = mountBody.ToArray();
        // Independently calculated PA checksum for the six fixture mount records above.
        const uint checksum = 0x44147A70;
        using var papgt = new MemoryStream();
        if (compactDlc) papgt.Write([0x81, 0x16, (byte)mounts.Length, 2]);
        else { WriteUInt32(papgt, 0); WriteUInt32(papgt, checksum); WriteUInt32(papgt, (uint)mounts.Length); }
        papgt.Write(mountBytes);
        if (compactDlc) papgt.Write(new byte[64]);
        Directory.CreateDirectory(Path.Combine(fixture.Root, "meta"));
        await File.WriteAllBytesAsync(Path.Combine(fixture.Root, "meta", "0.papgt"), papgt.ToArray()).ConfigureAwait(false);
        if (compactDlc)
        {
            var dlcRoot = Path.Combine(fixture.Root, "dlc", "dlc_01");
            var dlcRow = Row(4001, "DLC_Helm", "12345681", true);
            var baseOverride = Row(1234, "Updated_Sword", "12345678", true);
            using var dlcHeader = new MemoryStream();
            WriteUInt16(dlcHeader, 2); WriteUInt32(dlcHeader, 4001); WriteUInt32(dlcHeader, 0);
            WriteUInt32(dlcHeader, 1234); WriteUInt32(dlcHeader, (uint)dlcRow.Length);
            await BuildPackageAsync(dlcRoot, "0008", new[]
            {
                (tableRoot + "iteminfo.dlc_01.staticinfobody", dlcRow.Concat(baseOverride).ToArray()),
                (tableRoot + "iteminfo.dlc_01.staticinfoheader", dlcHeader.ToArray()),
                (tableRoot + "stringinfo.dlc_01.staticinfobody", strings.ToArray()),
                (tableRoot + "stringinfo.dlc_01.staticinfoheader", stringHeader.ToArray()),
                (locRoot + "eng/item.dlc_01.paloc", BuildLocalization("12345681", "DLC Helmet")),
            }).ConfigureAwait(false);
            Directory.CreateDirectory(Path.Combine(dlcRoot, "meta"));
            using var dlcMount = new MemoryStream();
            dlcMount.Write([0x81, 0x16, 1, 2]);
            WriteUInt32(dlcMount, 0x7FFF00); WriteUInt32(dlcMount, 0); WriteUInt32(dlcMount, 0);
            WriteUInt32(dlcMount, 5); dlcMount.Write(Encoding.ASCII.GetBytes("0008\0")); dlcMount.Write(new byte[64]);
            await File.WriteAllBytesAsync(Path.Combine(dlcRoot, "meta", "0.papgt"), dlcMount.ToArray()).ConfigureAwait(false);
        }
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateDuplicateOverridesAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-overrides-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        const string duplicatePath = "character/model/duplicate.pac";
        await BuildPackageAsync(
            root,
            "0009",
            [(duplicatePath, new byte[] { 0x01 })]).ConfigureAwait(false);
        await BuildPackageAsync(
            root,
            "dmm1",
            [(duplicatePath, new byte[] { 0x02 })]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateSortParityAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-sort-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        await BuildPackageAsync(
            root,
            "0009",
            [
                ("roles/sidecar.pac_xml", new byte[] { 0x01 }),
                ("roles/model.pac", new byte[] { 0x02 }),
                ("roles/property.pamhc", new byte[] { 0x03 }),
                ("names/item10.bin", new byte[] { 0x04 }),
                ("names/item2.bin", new byte[] { 0x05 }),
            ]).ConfigureAwait(false);
        return fixture;
    }

    public static async Task<SyntheticArchiveFixture> CreateExtensionSearchAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-extension-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        var payloads = Enumerable.Range(0, 9000)
            .Select(index => ($"texture/.pac/nude_distractor{index:D5}.dds", new byte[] { 1 }))
            .ToList();
        payloads.AddRange([
            ("character/model/nude_body2.pac", new byte[] { 1, 2 }),
            ("character/model/nude_body10.pac", new byte[] { 1, 2, 3 }),
            ("character/model/armored_body.pac", new byte[] { 1 }),
            ("other/nude_body.pac", new byte[] { 1 }),
            ("character/model/nude_body.pac_xml", new byte[] { 1 }),
            ("character/model/nude_body.pam", new byte[] { 1 }),
        ]);
        await BuildPackageAsync(root, "0009", payloads).ConfigureAwait(false);
        return fixture;
    }

    /// <summary>
    /// A folder tree whose names sit on the boundaries a prefix search gets wrong:
    /// '_' next to a letter (where uppercase and lowercase orderings disagree), a file
    /// whose name is a folder name plus an extension, and a folder that is a prefix of
    /// its sibling.
    /// </summary>
    public static async Task<SyntheticArchiveFixture> CreateFolderHierarchyAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-folders-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        var payloads = new List<(string Path, byte[] Bytes)>
        {
            ("tree/a_b/one.pac", [0x01]),
            ("tree/a_b/two.pac", [0x02]),
            ("tree/ab/three.pac", [0x03]),
            ("tree/a.pac", [0x04]),
            ("tree/a_b.pac", [0x05]),
            ("tree/zz/deep/leaf.bin", [0x06]),
            ("other/x.pac", [0x07]),
        };
        for (var index = 1; index <= 5; index++)
        {
            payloads.Add(($"tree/file{index:00}.bin", [(byte)(0x10 + index)]));
        }
        await BuildPackageAsync(root, "0009", payloads).ConfigureAwait(false);
        return fixture;
    }

    /// <summary>
    /// Paths whose stored order an uppercase-folding comparer reads as descending,
    /// because '_' (0x5F) sorts before a lowercase letter and after an uppercase one.
    /// A binary search using the wrong fold walks past entries that are present.
    /// </summary>
    public static async Task<SyntheticArchiveFixture> CreateUnderscoreOrderingAsync()
    {
        var root = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-underscore-{Guid.NewGuid():N}");
        Directory.CreateDirectory(root);
        var fixture = new SyntheticArchiveFixture(root);
        var payloads = new List<(string Path, byte[] Bytes)>();
        var index = 0;
        foreach (var name in UnderscoreOrderingPaths)
        {
            payloads.Add((name, [(byte)(index++ & 0xFF)]));
        }
        await BuildPackageAsync(root, "0009", payloads).ConfigureAwait(false);
        return fixture;
    }

    /// <summary>Every path <see cref="CreateUnderscoreOrderingAsync"/> stores.</summary>
    public static IReadOnlyList<string> UnderscoreOrderingPaths { get; } = BuildUnderscoreOrderingPaths();

    private static string[] BuildUnderscoreOrderingPaths()
    {
        var paths = new List<string>
        {
            "motion/facial/group_0080__00073.paa",
            "motion/facial/group_0080_globalgametrack_00064.paa",
            "motion/facial/group_0080_npc_01_00044.paa",
            "motion/facial/run_f_turn90r_stt_footr_00.paa",
            "motion/facial/run_fd_25_ing_00.paa",
            "motion/facial/run_turn180r_00.paa",
            "motion/facial/runfast_f_ing_00.paa",
        };

        // Padding either side, so the search has to traverse the inverted neighbours
        // rather than land on them from the first probe.
        for (var index = 0; index < 64; index++)
        {
            paths.Add($"motion/aaa/filler_{index:000}.paa");
            paths.Add($"motion/zzz/filler_{index:000}.paa");
        }
        return [.. paths];
    }

    public ValueTask DisposeAsync()
    {
        try
        {
            Directory.Delete(Root, recursive: true);
        }
        catch (IOException)
        {
            // Memory maps can release just after the test scope; temp cleanup is best-effort.
        }
        try
        {
            if (Directory.Exists(OutputRoot)) Directory.Delete(OutputRoot, recursive: true);
        }
        catch (IOException)
        {
            // Export handles can release just after the test scope.
        }
        return ValueTask.CompletedTask;
    }

    private static byte[] BuildPamt(IReadOnlyList<EntrySpec> entries)
    {
        using var output = new MemoryStream();
        WriteUInt32(output, 0);
        WriteUInt32(output, 1);
        WriteUInt32(output, 0);
        WriteUInt32(output, 0);
        WriteUInt32(output, 0);
        WriteUInt32(output, 0);
        WriteUInt32(output, 0);

        using var names = new MemoryStream();
        var nameOffsets = new List<uint>();
        foreach (var entry in entries)
        {
            nameOffsets.Add(checked((uint)names.Position));
            WriteUInt32(names, uint.MaxValue);
            var path = Encoding.UTF8.GetBytes(entry.Path);
            if (path.Length > byte.MaxValue) throw new InvalidOperationException("Synthetic path is too long.");
            names.WriteByte((byte)path.Length);
            names.Write(path);
        }
        WriteUInt32(output, checked((uint)names.Length));
        names.Position = 0;
        names.CopyTo(output);
        WriteUInt32(output, 0);
        WriteUInt32(output, checked((uint)entries.Count));
        for (var index = 0; index < entries.Count; index++)
        {
            var entry = entries[index];
            WriteUInt32(output, nameOffsets[index]);
            WriteUInt32(output, entry.Offset);
            WriteUInt32(output, entry.StoredSize);
            WriteUInt32(output, entry.OriginalSize);
            WriteUInt16(output, 0);
            WriteUInt16(output, entry.Flags);
        }
        return output.ToArray();
    }

    private static async Task BuildPackageAsync(
        string root,
        string package,
        IReadOnlyList<(string Path, byte[] Bytes)> payloads)
    {
        var packageRoot = Path.Combine(root, package);
        Directory.CreateDirectory(packageRoot);
        var pazPath = Path.Combine(packageRoot, "0.paz");
        var entries = new List<EntrySpec>(payloads.Count);
        uint offset = 0;
        await using (var stream = new FileStream(
            pazPath,
            FileMode.CreateNew,
            FileAccess.Write,
            FileShare.None,
            4096,
            FileOptions.Asynchronous))
        {
            foreach (var payload in payloads)
            {
                await stream.WriteAsync(payload.Bytes).ConfigureAwait(false);
                entries.Add(new EntrySpec(
                    payload.Path,
                    offset,
                    checked((uint)payload.Bytes.Length),
                    checked((uint)payload.Bytes.Length),
                    0));
                offset = checked(offset + (uint)payload.Bytes.Length);
            }
            await stream.FlushAsync().ConfigureAwait(false);
            stream.Flush(flushToDisk: true);
        }
        await File.WriteAllBytesAsync(Path.Combine(packageRoot, "0.pamt"), BuildPamt(entries)).ConfigureAwait(false);
    }

    private static byte[] BuildItemInfo(
        uint itemId,
        string internalName,
        string localizationId,
        uint exactModelHash,
        uint relatedModelHash)
    {
        ReadOnlySpan<byte> marker =
        [
            0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x07, 0x70, 0x00, 0x00, 0x00,
        ];
        using var output = new MemoryStream();
        var name = Encoding.ASCII.GetBytes(internalName);
        WriteUInt32(output, itemId);
        WriteUInt32(output, checked((uint)name.Length));
        output.Write(name);
        output.Write(marker);
        output.Write(new byte[16]);
        var localization = Encoding.ASCII.GetBytes(localizationId);
        WriteUInt32(output, checked((uint)localization.Length));
        output.Write(localization);
        output.WriteByte(0x0E);
        output.WriteByte(0);
        output.WriteByte(0);
        WriteUInt32(output, 6);
        WriteUInt32(output, 6);
        WriteUInt32(output, 0x11111111);
        WriteUInt32(output, 0x22222222);
        WriteUInt32(output, 0x33333333);
        WriteUInt32(output, 0x44444444);
        WriteUInt32(output, 0x55555555);
        WriteUInt32(output, 0x66666666);
        output.WriteByte(0x0F);
        output.WriteByte(0);
        output.WriteByte(0);
        WriteUInt32(output, 2);
        WriteUInt32(output, 2);
        WriteUInt32(output, exactModelHash);
        WriteUInt32(output, relatedModelHash);
        output.Write(new byte[32]);
        return output.ToArray();
    }

    /// <summary>
    /// StringInfo rows as the current game writes them: four zero bytes, the key
    /// (the text's hash), one zero byte, the length, then the text. The next row
    /// therefore starts with zero bytes right after the text.
    /// </summary>
    private static byte[] BuildStringInfo(params string[] values)
    {
        using var output = new MemoryStream();
        foreach (var value in values.Append("Trailing_Row"))
        {
            var bytes = Encoding.UTF8.GetBytes(value);
            WriteUInt32(output, 0);
            WriteUInt32(output, Cdmw.FullArchive.Core.ArchiveNameIndexBuilder.ModelNameHash(value));
            output.WriteByte(0);
            WriteUInt32(output, checked((uint)bytes.Length));
            output.Write(bytes);
        }
        return output.ToArray();
    }

    private static byte[] BuildLocalization(string id, string value)
    {
        using var output = new MemoryStream();
        var idBytes = Encoding.ASCII.GetBytes(id);
        var valueBytes = Encoding.UTF8.GetBytes(value);
        WriteUInt32(output, checked((uint)idBytes.Length));
        output.Write(idBytes);
        WriteUInt32(output, checked((uint)valueBytes.Length));
        output.Write(valueBytes);
        return output.ToArray();
    }

    private static byte[] EncodeLz4Literal(byte[] bytes)
    {
        using var output = new MemoryStream();
        if (bytes.Length < 15)
        {
            output.WriteByte((byte)(bytes.Length << 4));
        }
        else
        {
            output.WriteByte(0xF0);
            var remaining = bytes.Length - 15;
            while (remaining >= 255)
            {
                output.WriteByte(255);
                remaining -= 255;
            }
            output.WriteByte((byte)remaining);
        }
        output.Write(bytes);
        return output.ToArray();
    }

    private static (byte[] Payload, byte[] Pathc) BuildPartialDds()
    {
        var header = new byte[0x80];
        "DDS "u8.CopyTo(header);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(4), 124);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(8), 0x00081007);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(12), 4);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(16), 4);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(20), 8);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(28), 1);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(32), 9);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(36), 8);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(76), 32);
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(80), 4);
        "DXT1"u8.CopyTo(header.AsSpan(84));
        BinaryPrimitives.WriteUInt32LittleEndian(header.AsSpan(108), 0x00001000);

        using var payload = new MemoryStream();
        payload.Write(header);
        payload.WriteByte(0x80);
        payload.Write([1, 2, 3, 4, 5, 6, 7, 8]);

        using var pathc = new MemoryStream();
        WriteUInt32(pathc, 0);
        WriteUInt32(pathc, 0);
        WriteUInt32(pathc, 0x80);
        WriteUInt32(pathc, 1);
        WriteUInt32(pathc, 1);
        WriteUInt32(pathc, 0);
        WriteUInt32(pathc, 0);
        pathc.Write(header);
        WriteUInt32(pathc, 0x54E11B82);
        WriteUInt16(pathc, 0);
        pathc.WriteByte(0);
        pathc.WriteByte(0);
        pathc.Write(new byte[16]);
        return (payload.ToArray(), pathc.ToArray());
    }

    private static void WriteUInt16(Stream stream, ushort value)
    {
        Span<byte> bytes = stackalloc byte[2];
        BinaryPrimitives.WriteUInt16LittleEndian(bytes, value);
        stream.Write(bytes);
    }

    private static void WriteUInt32(Stream stream, uint value)
    {
        Span<byte> bytes = stackalloc byte[4];
        BinaryPrimitives.WriteUInt32LittleEndian(bytes, value);
        stream.Write(bytes);
    }

    private sealed record EntrySpec(string Path, uint Offset, uint StoredSize, uint OriginalSize, ushort Flags);
}
