using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using Cdmw.Archive.Content;
using Cdmw.FullArchive.Contracts;
using Cdmw.FullArchive.Core;
using Cdmw.FullArchive.Worker;

namespace Cdmw.FullArchive.Tests;

internal static class FullArchiveTestRunner
{
    public static async Task<int> RunAsync(bool archiveQueryOnly = false, bool itemCatalogueOnly = false, bool previewDependenciesOnly = false, bool archiveDiscoveryOnly = false, bool scannerRecoveryOnly = false, bool cacheMaintenanceOnly = false)
    {
        var tests = new (string Name, Func<Task> Run)[]
        {
            ("cancelled_reply_stays_one_line", CancelledReplyStaysOneLineAsync),
            ("cache_layout_compatibility", CacheLayoutMigrationAsync),
            ("legacy_generation_and_prepared_cache", LegacyGenerationAndPreparedCacheAsync),
            ("native_and_generation_cache", NativeAndGenerationCacheAsync),
            ("cache_maintenance_growth_release", CacheMaintenanceTests.GrowthAndReleaseAsync),
            ("cache_maintenance_warm_coalescing", CacheMaintenanceTests.WarmOpenAndCoalescingAsync),
            ("cache_maintenance_urgent_notifications", CacheMaintenanceTests.UrgentNotificationsAsync),
            ("cache_maintenance_abandoned_staging", CacheMaintenanceTests.AbandonedStagingAsync),
            ("cache_maintenance_separate_owners", CacheMaintenanceTests.SeparateOwnersAsync),
            ("cache_maintenance_mid_sweep_release", CacheMaintenanceTests.MidSweepReleaseRetiresGenerationAsync),
            ("cache_maintenance_immutable_manifest", CacheMaintenanceTests.PublishedManifestRemainsImmutableAsync),
            ("cache_maintenance_locked_files", CacheMaintenanceTests.LockedFilesAsync),
            ("cache_maintenance_busy_open_cancellation", CacheMaintenanceTests.BusyOpenCancellationAsync),
            ("cache_maintenance_scope_retirement", CacheMaintenanceTests.ScopeAndInterruptedRetirementAsync),
            ("cache_maintenance_pointer_outside_cache", CacheMaintenanceTests.PointerOutsideCacheAsync),
            ("export_destination_outside_game_and_cache", PathSafetyTests.ExportDestinationAsync),
            ("item_catalogue_language_names", PathSafetyTests.LanguageNamesAsync),
            ("index_sources_inside_package_root", PathSafetyTests.TamperedIndexAsync),
            ("link_tags_only_junctions_and_symbolic_links", PathSafetyTests.LinkTagsAsync),
            ("name_index_prefab_paths_linear", PathSafetyTests.PrefabPathsLinearAsync),
            ("name_index_joined_display_names_bounded", PathSafetyTests.JoinedDisplayNamesAsync),
            ("archive_discovery_excludes_backups", ArchiveDiscoveryTests.ScanAndExportAsync),
            ("existing_backup_cache_is_rebuilt", ArchiveDiscoveryTests.ExistingBackupCacheAsync),
            ("custom_ignored_folders", ArchiveDiscoveryTests.CustomFoldersAsync),
            ("removable_default_ignored_folders", ArchiveDiscoveryTests.RemovableDefaultsAsync),
            ("compact_dependency_index", CompactDependencyIndexAsync),
            ("query_lookup_search_prepare_export", QueryLookupSearchPrepareExportAsync),
            ("preview_association_and_prepare_batch", PreviewAssociationAndPrepareBatchAsync),
            ("preview_npc_armour_rigs", PreviewNpcArmourRigsAsync),
            ("preview_boss_outfit_rig", PreviewBossOutfitRigAsync),
            ("concurrent_preview_preparation", PreviewPreparationTests.ConcurrentAsync),
            ("preview_preparation_wait_cancellation", PreviewPreparationTests.CancellationAsync),
            ("preview_material_dependency_closure", PreviewMaterialDependencyClosureAsync),
            ("preview_material_dependency_bounds", PreviewMaterialDependencyBoundsAsync),
            ("preview_pbd_material_dependencies", PreviewPbdMaterialDependenciesAsync),
            ("preview_animation_references", PreviewAnimationReferencesAsync),
            ("query_sort_parity", QuerySortParityAsync),
            ("text_search_matching_rules", TextSearchMatchingRulesAsync),
            ("dlc_package_folder", ArchiveQueryTests.DlcPackageFolderAsync),
            ("extension_index_query", ArchiveQueryTests.ExtensionSearchAsync),
            ("extension_index_cancellation", ArchiveQueryTests.CancellationAsync),
            ("extension_index_item_names", ArchiveQueryTests.ItemNamesAsync),
            ("query_category_counts", ArchiveQueryTests.CategoryCountsAsync),
            ("folder_children_prefix_walk", FolderChildrenPrefixWalkAsync),
            ("exact_path_lookup_follows_index_order", ExactPathLookupFollowsIndexOrderAsync),
            ("duplicate_override_state", DuplicateOverrideStateAsync),
            ("archive_name_index", ArchiveNameIndexAsync),
            ("current_item_names_and_mount_order", CurrentItemNamesAsync),
            ("item_catalogue_compact_dlc", CompactDlcItemsAsync),
            ("item_catalogue_explicit_icons", ItemCatalogIconTests.RunAsync),
            ("item_catalogue_dlc_definitions", ItemCatalogueDefinitionTests.RunAsync),
            ("item_catalogue_dlc_rows_replace_base_rows", ItemCatalogTextTests.DlcRowsReplaceBaseRowsAsync),
            ("item_catalogue_text_encoding", ItemCatalogTextTests.EncodingAsync),
            ("item_catalogue_indexed_3840", ItemCatalogTextTests.Indexed3840Async),
            ("item_catalogue_compressed_localization", ItemCatalogTextTests.CompressedAsync),
            ("item_catalogue_invalid_localization_container", ItemCatalogTextTests.InvalidContainerAsync),
            ("item_catalogue_paging_and_bounded_scope", ItemCataloguePagingAndBoundedScopeAsync),
            ("item_catalogue_hide_unequippable", ItemCatalogueHideUnequippableAsync),
            ("item_catalogue_truncation", ItemCatalogueTruncationAsync),
            ("item_catalogue_lite_category_parity", ItemCatalogueLiteCategoryParityAsync),
            ("character_catalogue_resolution_and_names", CharacterCatalogTests.CatalogueAsync),
            ("character_catalogue_compact_dlc", CharacterCatalogTests.CompactCatalogueAsync),
            ("character_catalogue_cache_and_cancellation", CharacterCatalogTests.CacheAsync),
            ("npc_catalogue_prefab_models", NpcCatalogTests.PrefabModelsAsync),
            ("npc_catalogue_outfits_search_and_wearers", NpcCatalogTests.CatalogueAsync),
            ("npc_catalogue_cache_and_cancellation", NpcCatalogTests.CacheAsync),
            ("catalogue_inventory_matches_full_walk", CatalogInventoryTests.RunAsync),
            ("preview_association_skips_pixel_and_sound_payloads", CatalogInventoryTests.OpaquePayloadsAsync),
            ("texture_usage_classification", TextureUsageClassificationAsync),
            ("bounded_protocol_reader", BoundedProtocolReaderAsync),
            ("source_independence_and_baseline", SourceIndependenceAndBaselineAsync),
            ("stdio_worker_ping_shutdown", StdioWorkerPingShutdownAsync),
            ("scanner_error_classification", ScannerErrorClassificationAsync),
            ("archive_failure_source", ArchiveDiscoveryTests.FailureSourceAsync),
        };
        if (cacheMaintenanceOnly)
        {
            tests = tests.Where(static test => test.Name.StartsWith("cache_maintenance_", StringComparison.Ordinal)
                || test.Name is "cache_layout_compatibility" or "legacy_generation_and_prepared_cache" or "native_and_generation_cache").ToArray();
        }
        if (scannerRecoveryOnly)
        {
            tests = tests.Where(static test => test.Name is "scanner_error_classification" or "cancelled_reply_stays_one_line" or "stdio_worker_ping_shutdown" or "archive_failure_source").ToArray();
        }
        if (archiveDiscoveryOnly)
        {
            tests = tests.Where(static test => test.Name is "native_and_generation_cache"
                or "archive_discovery_excludes_backups" or "existing_backup_cache_is_rebuilt" or "custom_ignored_folders"
                or "removable_default_ignored_folders").ToArray();
        }
        if (archiveQueryOnly)
        {
            tests = tests.Where(static test => test.Name is
                "query_lookup_search_prepare_export" or "query_sort_parity" or "text_search_matching_rules" or
                "item_catalogue_paging_and_bounded_scope" or
                "extension_index_query" or "extension_index_cancellation" or "extension_index_item_names" or
                "query_category_counts").ToArray();
        }
        if (itemCatalogueOnly)
        {
            tests = tests.Where(static test => test.Name.StartsWith("item_catalogue_", StringComparison.Ordinal)
                || test.Name == "current_item_names_and_mount_order"
                || test.Name == "archive_name_index").ToArray();
        }
        if (previewDependenciesOnly)
        {
            tests = tests.Where(static test => test.Name is "preview_association_and_prepare_batch"
                or "preview_npc_armour_rigs" or "preview_boss_outfit_rig" or "preview_material_dependency_closure" or "preview_material_dependency_bounds"
                or "preview_pbd_material_dependencies" or "preview_animation_references").ToArray();
        }
        var failures = new List<string>();
        foreach (var test in tests)
        {
            try
            {
                await test.Run().ConfigureAwait(false);
                Console.WriteLine($"PASS {test.Name}");
            }
            catch (Exception exception)
            {
                failures.Add($"{test.Name}: {exception}");
                Console.Error.WriteLine($"FAIL {test.Name}: {exception.Message}");
            }
        }
        if (failures.Count == 0)
        {
            Console.WriteLine($"CDMW full archive tests: PASS ({tests.Length})");
            return 0;
        }
        Console.Error.WriteLine(string.Join(Environment.NewLine + Environment.NewLine, failures));
        return 1;
    }

    private static Task ScannerErrorClassificationAsync()
    {
        var cases = new (Exception Error, string Code)[]
        {
            (new IOException("sharing violation", unchecked((int)0x80070020)), "file_sharing"),
            (new IOException("lock violation", unchecked((int)0x80070021)), "file_sharing"),
            (new UnauthorizedAccessException("access denied"), "permission_denied"),
            (new Win32Exception(5, "helper access denied"), "permission_denied"),
            (new Win32Exception(32, "helper sharing violation"), "file_sharing"),
            (new Win32Exception(33, "helper lock violation"), "file_sharing"),
            (new Win32Exception(193, "invalid helper image"), "backend_incompatible"),
            (new Win32Exception(216, "incompatible helper architecture"), "backend_incompatible"),
            (new FileNotFoundException("helper missing", "cdmw-archive-accelerator.exe"), "worker_missing"),
            (new FileNotFoundException("source missing", "0.paz"), "source_missing"),
            (new DllNotFoundException("native missing"), "worker_missing"),
            (new BadImageFormatException("incompatible helper"), "backend_incompatible"),
            (new NativeArchiveException(NativeStatus.FormatError, "invalid index"), "invalid_archive"),
            (new TimeoutException("indexer timed out"), "operation_timeout"),
            (new InvalidOperationException("exact unknown diagnostic"), "worker_failure"),
        };
        foreach (var (exception, expected) in cases)
        {
            var error = WorkerServer.ClassifyFailure(exception);
            if (error.Code != expected || error.Message != exception.Message || error.Detail != exception.ToString())
                throw new InvalidOperationException($"Incorrect scanner failure classification: {expected} / {error.Code}");
            var json = JsonSerializer.Serialize(error, WorkerProtocol.JsonOptions);
            using var document = JsonDocument.Parse(json);
            if (document.RootElement.EnumerateObject().Count() != 3)
                throw new InvalidOperationException("Worker error wire fields changed.");
        }
        return Task.CompletedTask;
    }

    /// <summary>A request cancelled while its long reply is going out must not leave half a line behind.</summary>
    private static async Task CancelledReplyStaysOneLineAsync()
    {
        var cacheRoot = TempDirectory("cancelled-reply");
        try
        {
            using var cancellation = new CancellationTokenSource();
            using var output = new CancelOnFirstWriteStream(cancellation);
            using var writer = new StreamWriter(output, new UTF8Encoding(false), 16 * 1024, leaveOpen: true)
            {
                AutoFlush = true,
                NewLine = "\n",
            };
            var server = new WorkerServer(Stream.Null, output, cacheRoot);
            var request = new WorkerMessage(
                WorkerProtocol.Version, Guid.NewGuid(), 0, null, WorkerProtocol.Ping, WorkerMessageStatus.Request, null, null);
            try
            {
                await server.WriteAsync(
                    writer,
                    WorkerProtocol.Response(request, WorkerMessageStatus.Result, new { text = new string('x', 200_000) }),
                    cancellation.Token);
            }
            catch (OperationCanceledException)
            {
            }
            await server.WriteAsync(
                writer,
                WorkerProtocol.Response(request, WorkerMessageStatus.Cancelled, new { cancelled = true }),
                CancellationToken.None);
            var lines = Encoding.UTF8.GetString(output.ToArray()).Split('\n', StringSplitOptions.RemoveEmptyEntries);
            foreach (var line in lines)
            {
                using var _ = JsonDocument.Parse(line);
            }
            if (lines.Length != 2)
                throw new InvalidOperationException($"Expected two whole messages, found {lines.Length}.");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    /// <summary>Cancels while the first part of a message is written, as a user choosing another file does.</summary>
    private sealed class CancelOnFirstWriteStream(CancellationTokenSource cancellation) : MemoryStream
    {
        public override ValueTask WriteAsync(ReadOnlyMemory<byte> buffer, CancellationToken cancellationToken = default)
        {
            cancellationToken.ThrowIfCancellationRequested();
            Write(buffer.Span);
            cancellation.Cancel();
            return ValueTask.CompletedTask;
        }
    }

    private static Task CacheLayoutMigrationAsync()
    {
        var cacheRoot = TempDirectory("cache-layout");
        try
        {
            var legacyRoot = Path.Combine(cacheRoot, "catalogue_v2");
            Directory.CreateDirectory(legacyRoot);
            var markerPath = Path.Combine(legacyRoot, "legacy-marker.txt");
            File.WriteAllText(markerPath, "existing cache");

            var cache = new ArchiveCacheStore(cacheRoot);
            var expectedRoot = legacyRoot;
            Require(
                StringComparer.OrdinalIgnoreCase.Equals(cache.CatalogueRoot, expectedRoot),
                "the archive catalogue did not use the structured index cache lane");
            Require(
                File.Exists(Path.Combine(expectedRoot, "legacy-marker.txt")) && Directory.Exists(legacyRoot),
                "the legacy catalogue cache was moved while prepared paths may be in use");
            var fresh = new ArchiveCacheStore(Path.Combine(cacheRoot, "fresh"));
            Require(fresh.CatalogueRoot == Path.Combine(cacheRoot, "fresh", "index", "c2"), "fresh catalogue root is not compact");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
        return Task.CompletedTask;
    }

    private static async Task LegacyGenerationAndPreparedCacheAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("legacy-generation");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            string generationPath;
            string preparedName;
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
                generationPath = sessions.GetRequired(handle.SessionId).GenerationPath;
                var prepared = await new ArchiveEntryPreparationService(sessions, native).PrepareAsync(
                    new PrepareEntryRequest(handle.SessionId, 2), CancellationToken.None).ConfigureAwait(false);
                preparedName = Path.GetFileName(prepared.PreparedPath);
                Require(preparedName[..^4].Length == 64, "prepared identity hash was shortened");
                Require(Path.GetRelativePath(generationPath, prepared.PreparedPath).StartsWith("p" + Path.DirectorySeparatorChar), "prepared path is not compact");
            }
            // Recreate the old on-disk layout only after all mapped fixture sessions close.
            await cache.WaitForMaintenanceAsync(CancellationToken.None).ConfigureAwait(false);
            Directory.Move(Path.Combine(generationPath, "p"), Path.Combine(generationPath, "prepared"));
            var family = Directory.GetParent(generationPath)!.Parent!.FullName;
            Directory.Move(Path.Combine(family, "g"), Path.Combine(family, "generations"));
            var legacyRoot = Path.Combine(cacheRoot, "index", "catalogue_v2");
            Directory.Move(cache.CatalogueRoot, legacyRoot);
            var reopenedCache = new ArchiveCacheStore(cacheRoot);
            Require(reopenedCache.CatalogueRoot == legacyRoot, "legacy root was moved");
            using (var sessions = new ArchiveSessionManager(native, reopenedCache))
            {
                var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
                Require(handle.CacheHit, "legacy generation was not reused");
                var prepared = await new ArchiveEntryPreparationService(sessions, native).PrepareAsync(
                    new PrepareEntryRequest(handle.SessionId, 2), CancellationToken.None).ConfigureAwait(false);
                Require(prepared.PreparedPath.Contains(Path.DirectorySeparatorChar + "prepared" + Path.DirectorySeparatorChar), "legacy prepared file was moved");
                Require(Path.GetFileName(prepared.PreparedPath) == preparedName, "prepared hash identity changed");
                Require(await File.ReadAllTextAsync(prepared.PreparedPath).ConfigureAwait(false) == "Hello Crimson\nline 2", "legacy prepared bytes changed");
                var fresh = await sessions.RefreshAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
                var freshPath = sessions.GetRequired(fresh.SessionId).GenerationPath;
                Require(Directory.GetParent(freshPath)!.Name == "g", "refreshed generation is not compact");
                Require(File.Exists(prepared.PreparedPath), "active legacy prepared file was pruned");
            }
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static Task TextureUsageClassificationAsync()
    {
        Require(
            ArchiveContentClassification.ClassifyTextureUsage("equipment/metal_sword_d.dds") == ArchiveTextureUsageKind.Color
            && ArchiveEntryClassifier.Classify("equipment/metal_sword_d.dds", ".dds") == ArchiveEntryRole.Image,
            "a terminal color suffix lost to an earlier material-like word");
        Require(
            ArchiveContentClassification.ClassifyTextureUsage("equipment/sword_nrm.dds") == ArchiveTextureUsageKind.NormalMap
            && ArchiveEntryClassifier.Classify("equipment/sword_nrm.dds", ".dds") == ArchiveEntryRole.Normal,
            "normal-map suffix classification drifted");
        Require(
            new[] { "_m", "_ma", "_mg", "_mask", "_orm", "_mra", "_ao", "_roughness", "_metallic", "_specular" }
                .All(suffix => ArchiveContentClassification.ClassifyTextureUsage($"equipment/sword{suffix}.dds") == ArchiveTextureUsageKind.MaterialMap),
            "a material-map suffix family is missing");
        Require(
            ArchiveContentClassification.ClassifyTextureUsage("equipment/metal_sword_detail.dds") == ArchiveTextureUsageKind.Unknown
            && ArchiveEntryClassifier.Classify("equipment/metal_sword_detail.dds", ".dds") == ArchiveEntryRole.Image,
            "unknown DDS semantics are still inferred from a word elsewhere in the name");
        return Task.CompletedTask;
    }

    private static async Task ItemCataloguePagingAndBoundedScopeAsync()
    {
        var catalog = ArchiveItemCatalog.FromRecords(
        [
            new ArchiveItemCatalogRecord(
                10,
                "steel_sword",
                "Steel Sword",
                ["Steel Sword"],
                [123u],
                ["steel_sword"],
                ["equipment/weapon/steel_sword.pac"],
                ["ui/icon/steel_sword.dds"]),
            new ArchiveItemCatalogRecord(
                11,
                "leather_glove",
                "Leather Glove",
                ["Leather Glove"],
                [],
                ["leather_glove"],
                ["equipment/hand/leather_glove.pac"],
                []),
        ]);
        var byName = catalog.Search("steel", null, null, 0, 72);
        var byCategory = catalog.Search("", "Armor", null, 0, 72);
        Require(
            catalog.Count == 2
            && byName.TotalMatches == 1
            && byName.Items[0].ItemId == 10
            && byCategory.TotalMatches == 1
            && byCategory.Items[0].ItemId == 11
            && catalog.CategoryFacets.Count == 2,
            "item catalogue search, classification, or category facets changed");

        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("bounded-entry-query");
        try
        {
            var native = new NativeArchiveCore();
            native.EnsureCompatible();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var session = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var queries = new ArchiveQueryService(sessions);
            var query = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId, EntryIds: [3, 1, 3]),
                17,
                CancellationToken.None).ConfigureAwait(false);
            var page = queries.FetchPage(session.SessionId, new FetchPageRequest(query.QueryId));
            Require(
                page.TotalMatches == 2
                && page.Rows.Select(static row => row.EntryId).SequenceEqual([3L, 1L]),
                "bounded entry-id query did not preserve a unique server-owned scope");
            var unboundedProgress = new List<ProgressUpdate>();
            var unboundedQuery = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId, EntryIds: []),
                18,
                CancellationToken.None,
                update =>
                {
                    unboundedProgress.Add(update);
                    return Task.CompletedTask;
                }).ConfigureAwait(false);
            var unboundedPage = queries.FetchPage(
                session.SessionId,
                new FetchPageRequest(unboundedQuery.QueryId, PageSize: 2));
            Require(
                unboundedQuery.TotalMatches == session.EntryCount
                && unboundedPage.Rows.Select(static row => row.EntryId).SequenceEqual([0L, 1L])
                && unboundedProgress.Select(static update => update.Phase).SequenceEqual(["query_direct"]),
                "an unfiltered query must retain native index order without rescanning every entry");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task ItemCatalogueHideUnequippableAsync()
    {
        static ArchiveItemCatalogRecord Gear(int id, string name, string description, bool dlc = false, string slot = "Helm") =>
            new(id, $"kit_{id}", name, [], [], ["shared_model"], [], [], Description: description, EquipType: slot, IsDlc: dlc);
        var catalog = ArchiveItemCatalog.FromRecords(
        [
            Gear(1, "A", "Though it cannot be equipped, it can be sold at a shop or donated to the camp."),
            Gear(2, "B", "This cannot be equipped by Kliff.", dlc: true),
            Gear(3, "C", "Cannot be equipped.", dlc: true),
            Gear(4, "D Helm", "", slot: ""),
            Gear(5, "E", "CANNOT BE EQUIPPED", dlc: true, slot: "Ring"),
        ]);
        await using var fixture = await SyntheticArchiveFixture.CreateAsync();
        var native = new NativeArchiveCore();
        var cache = new ArchiveCacheStore(Path.Combine(fixture.Root, "cache"));
        using var sessions = new ArchiveSessionManager(native, cache);
        var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None);
        sessions.GetRequired(handle.SessionId).SetCatalogue(ArchiveNameIndex.Empty, catalog);
        var builder = new ArchiveItemCatalogBuildService(sessions, native);
        var service = new ArchiveItemCatalogService(sessions, builder);
        var request = new ItemCatalogSearchRequest(handle.SessionId, "kit", "Armor", "Head", PageSize: 1);
        var all = await service.SearchAsync(request, null, CancellationToken.None);
        Require(all.TotalMatches == 4 && all.Items.Single().ItemId == 1, "Unfiltered gear must include broken items");
        var filtered = request with { HideUnequippable = true };
        var page = await service.SearchAsync(filtered with { PageStart = 1 }, null, CancellationToken.None);
        Require(page.TotalMatches == 2 && page.Items.Single().ItemId == 4,
            "Filter before paging and keep armor with no detected equip slot or description");
        Require(page.Categories.Contains(new ItemCatalogCategoryFacet("Armor", "Head", 2, 1))
            && page.Categories.Contains(new ItemCatalogCategoryFacet("Accessory", "Ring", 0, 0)),
            "Counts must follow the filter without losing empty groups");
        var dlc = await service.SearchAsync(filtered with { OnlyDlc = true }, null, CancellationToken.None);
        Require(dlc.TotalMatches == 1 && dlc.Items.Single().ItemId == 2, "A wearer restriction must not hide a DLC item");
        var scopes = new ArchiveItemCatalogScopeService(sessions, builder, new ArchiveLookupService(sessions, cache, native));
        var scope = new ItemCatalogScopeRequest(handle.SessionId, Query: "kit", HideUnequippable: true);
        Require((await scopes.ResolveAsync(scope, null, CancellationToken.None)).ItemCount == 2,
            "A query scope must skip unequippable gear");
        Require((await scopes.ResolveAsync(scope with { ItemIds = [1, 2, 3, 4], OnlyDlc = true }, null, CancellationToken.None)).ItemCount == 1,
            "An explicit scope must honor both filters");

        var fitCatalog = ArchiveItemCatalog.FromRecords([
            Gear(11, "Male", "") with { WearerMask = 1 },
            Gear(12, "Female", "", dlc: true) with { WearerMask = 2 },
            Gear(13, "Shared", "") with { WearerMask = 3 },
            Gear(14, "No metadata", ""),
            Gear(15, "NPC only", "") with { WearerMask = 0 },
            Gear(16, "Broken", "Cannot be equipped.") with { WearerMask = 3 },
            Gear(17, "Test", "") with { WearerMask = 1, TestMemo = true },
            Gear(18, "Horse", "", slot: "HorseArmor") with { WearerMask = 0 },
            Gear(19, "Witch", "") with { WearerMask = 32 },
            Gear(20, "Unrestricted", "") with { WearerMask = 64 },
            Gear(21, "Hidden", "", slot: "HiddenEquip") with { WearerMask = 4 },
            Gear(22, "Yann", "") with { WearerMask = 8 },
            Gear(23, "Naira", "") with { WearerMask = 16 },
            Gear(24, "Test weapon", "", slot: "OneHandSword") with { InternalName = "TestSword" },
        ]);
        int[] Visible(string fit) => fitCatalog.Search("", "Armor", null, 0, 72, false, true, fit)
            .Items.Select(item => item.ItemId).Order().ToArray();
        Require(Visible("").SequenceEqual([11, 12, 13, 14, 19, 20, 22, 23]), "Hide NPC, hidden, test and broken gear");
        Require(Visible("female").SequenceEqual([12, 13, 19, 20, 23]), "Female player selectors and shared armor");
        Require(Visible("male").SequenceEqual([11, 13, 20, 22]), "Male player selectors and shared armor");
        Require(fitCatalog.Facets(true, "female").Contains(new ItemCatalogCategoryFacet("Armor", "Head", 5, 1)),
            "Armor fit must compose with hide and DLC counts");
        Require(fitCatalog.Search("", "Mount / Pet", null, 0, 72, false, true, "female").TotalMatches == 1,
            "Player selectors must never exclude mount equipment");
        Require(fitCatalog.Search("", "Weapon", null, 0, 72, false, true).TotalMatches == 0,
            "Developer test weapons stay out of filtered gear");
        sessions.GetRequired(handle.SessionId).SetCatalogue(ArchiveNameIndex.Empty, fitCatalog);
        var fitScope = new ItemCatalogScopeRequest(handle.SessionId, ItemIds: [11, 12, 13, 14, 15, 16],
            HideUnequippable: true, ArmorFit: "female");
        Require((await scopes.ResolveAsync(fitScope, null, CancellationToken.None)).ItemCount == 2,
            "Selected scope uses armor fit");
        Require((await scopes.ResolveAsync(fitScope with { ItemIds = null, Category = "Armor" }, null, CancellationToken.None)).ItemCount == 5,
            "Query scope uses armor fit");
    }

    private static async Task ItemCatalogueTruncationAsync()
    {
        static ArchiveItemCatalogRecord Gear(int id, string name, string[] paths) =>
            new(id, $"kit_{id}", name, [], [], [], paths, []);

        await using var fixture = await SyntheticArchiveFixture.CreateAsync();
        var native = new NativeArchiveCore();
        var cache = new ArchiveCacheStore(Path.Combine(fixture.Root, "cache"));
        using var sessions = new ArchiveSessionManager(native, cache);
        var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None);
        var builder = new ArchiveItemCatalogBuildService(sessions, native);
        var scopes = new ArchiveItemCatalogScopeService(sessions, builder, new ArchiveLookupService(sessions, cache, native));
        sessions.GetRequired(handle.SessionId).SetCatalogue(ArchiveNameIndex.Empty, ArchiveItemCatalog.FromRecords([
            Gear(21, "First", ["binary/blob.bin", "binary/blob.bin"]),
            Gear(22, "Second", ["text/hello.txt"])
        ]));
        var limited = new ItemCatalogScopeRequest(handle.SessionId, ItemIds: [21], MaximumResults: 1);
        var exact = await scopes.ResolveAsync(limited, null, CancellationToken.None);
        Require(!exact.Truncated && exact.DirectCount == 1, "Duplicate links at the exact limit are complete");
        var capped = await scopes.ResolveAsync(limited with { ItemIds = [21, 22] }, null, CancellationToken.None);
        Require(capped.Truncated && capped.DirectCount == 1 && capped.EntryIds.SequenceEqual(exact.EntryIds),
            "An additional distinct file after a full direct scope must report truncation");
        var skipped = await scopes.ResolveAsync(limited with { ItemIds = Enumerable.Range(100, 4097).ToArray() },
            null, CancellationToken.None);
        Require(skipped.Truncated && skipped.DirectCount == 0, "Capped input IDs must be reported even without matches");

        await using (var links = await SyntheticArchiveFixture.CreateAssociatedAssetsAsync())
        {
            var linked = await sessions.OpenAsync(new OpenArchiveRequest(links.Root), CancellationToken.None);
            var active = sessions.GetRequired(linked.SessionId);
            var paths = Enumerable.Range(0, 13).Select(i => active.ReadEntry(i).Path).ToArray();
            active.SetCatalogue(ArchiveNameIndex.Empty, ArchiveItemCatalog.FromRecords([
                Gear(30, "Outfit", paths)
            ]));
            var many = new ItemCatalogScopeRequest(linked.SessionId, ItemIds: [30]);
            var allLinks = await scopes.ResolveAsync(many, null, CancellationToken.None);
            var related = await scopes.ResolveAsync(many with { IncludeRelated = true }, null, CancellationToken.None);
            Require(!allLinks.Truncated && allLinks.DirectCount >= 13 && related.Truncated,
                "Skipping related lookups after the twelfth direct link must be visible to the caller");
        }
    }

    private static Task ItemCatalogueLiteCategoryParityAsync()
    {
        var cases = new (string InternalName, string DisplayName, string LocalizedName, string ModelStem, string Category, string Group)[]
        {
            ("OneHandSword_Gilded", "Gilded Longsword", "", "", "Weapon", "Sword"),
            ("Marni_Laser_Helm", "Marni Laser Helm", "", "", "Armor", "Head"),
            ("Bilibili_Earring", "Bilibili Earring", "", "", "Accessory", "Earrings"),
            ("Sungrovemanor_Homekey", "Sungrovemanor Homekey", "", "", "Quest / Document", "Key / Permit"),
            ("Bookcase_0001", "Bookcase 0001", "", "", "Housing / Prop", "Furniture"),
            ("Warrobot_Repairtool_01_L", "Warrobot Repairtool 01 L", "", "", "Tool", "Gathering Tool"),
            ("Charactercustomize_Damian_Tiehair", "Charactercustomize Damian Tiehair", "", "", "Character Customization", "Hair"),
            ("Uniform_Cat_Outfit", "Uniform Cat Outfit", "", "", "Mount / Pet", "Pet Gear"),
            ("Guard_Lantern_Hat", "Guard Lantern Hat", "", "", "Tool", "Light / Lantern"),
            ("Artisans_Hand", "Artisan's Hand", "", "", "Weapon", "Axe / Mace / Hammer"),
            // Translations do not classify: the display name is the English name.
            ("Unknown_Localized_Item", "Unknown Localized Item", "Silver Earring", "", "Item", "Unclassified"),
            ("Unknown_Fishing_Item", "The Claw", "", "itemcatch_fishingrod_01", "Tool", "Fishing"),
            ("Password_Token", "Password Token", "", "", "Quest / Document", "Token / Seal"),
            ("Opaque_Entry", "Opaque Entry", "", "", "Item", "Unclassified"),
        };
        var catalog = ArchiveItemCatalog.FromRecords(cases.Select(
            static (testCase, index) => new ArchiveItemCatalogRecord(
                1000 + index,
                testCase.InternalName,
                testCase.DisplayName,
                string.IsNullOrWhiteSpace(testCase.LocalizedName) ? [] : [testCase.LocalizedName],
                [],
                string.IsNullOrWhiteSpace(testCase.ModelStem) ? [] : [testCase.ModelStem],
                [],
                [])));

        for (var index = 0; index < cases.Length; index++)
        {
            var testCase = cases[index];
            Require(
                catalog.TryGet(1000 + index, out var item)
                && item is not null
                && item.Category == testCase.Category
                && item.Group == testCase.Group,
                $"Full Item Finder categorized '{testCase.DisplayName}' as "
                + $"'{item?.Category} / {item?.Group}' instead of Lite's "
                + $"'{testCase.Category} / {testCase.Group}'");
        }
        Require(
            !catalog.CategoryFacets.Any(static facet => facet.Category == "Equipment"),
            "the obsolete coarse Full-only Equipment taxonomy is still present");
        Require(
            catalog.Items.Where(static item => item.Group != "Unclassified")
                .All(static item => item.CategoryEvidence.Contains("Recovered", StringComparison.Ordinal)),
            "Lite-parity category evidence was not published for classified items");
        return Task.CompletedTask;
    }

    private static async Task NativeAndGenerationCacheAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("cache");
        try
        {
            var native = new NativeArchiveCore();
            native.EnsureCompatible();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var coldStarted = Stopwatch.StartNew();
            var first = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            coldStarted.Stop();
            Require(first.EntryCount == 4, "synthetic entry count changed");
            Require(first.IndexVersion == 3, "full archive index version changed");
            Require(!first.CacheHit, "first generation unexpectedly reported a cache hit");
            var firstSession = sessions.GetRequired(first.SessionId);
            Require(
                firstSession.ReadEntry(0).Path == "binary/blob.bin" &&
                firstSession.ReadEntry(1).Path == "materials/sample.material" &&
                firstSession.ReadEntry(2).Path == "text/hello.txt" &&
                firstSession.ReadEntry(3).Path == "texture/test.dds",
                "deterministic path and identity ordering changed");

            var rootId = ArchiveCacheStore.DeriveRootId(fixture.Root);
            var family = Path.Combine(cacheRoot, "index", "c2", rootId);
            Require(File.Exists(Path.Combine(family, "current.json")), "current pointer was not published");
            var firstGeneration = Directory.GetDirectories(Path.Combine(family, "g"))
                .Single(path => !Path.GetFileName(path).StartsWith(".", StringComparison.Ordinal));
            Require(File.Exists(Path.Combine(firstGeneration, "archive.ali")), "base index is missing");
            Require(File.Exists(Path.Combine(firstGeneration, "manifest.json")), "generation manifest is missing");
            // The derived index is built in the background, so it is expected once
            // the first consumer of it has been served, not at open.
            await new ArchiveLookupService(sessions, cache, native)
                .WarmAsync(first.SessionId, CancellationToken.None).ConfigureAwait(false);
            Require(File.Exists(Path.Combine(firstGeneration, "archive.adi")), "compact dependency index is missing");

            var warmStarted = Stopwatch.StartNew();
            var second = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            warmStarted.Stop();
            Require(second.CacheHit, "warm open did not reuse the current generation");
            Require(second.Fingerprint == first.Fingerprint, "warm fingerprint changed");

            File.SetLastWriteTimeUtc(fixture.Pamt, DateTime.UtcNow.AddSeconds(5));
            var refreshed = await sessions.RefreshAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            Require(refreshed.Fingerprint != first.Fingerprint, "refresh did not observe changed source metadata");
            Require(firstSession.ReadEntry(2).Path == "text/hello.txt", "old mapped generation stopped serving its active session");
            Require(Directory.GetDirectories(Path.Combine(family, "g")).Length >= 2, "active prior generation was pruned");

            var health = await cache.InspectAsync(fixture.Root, CancellationToken.None).ConfigureAwait(false);
            Require(health.State == "current", $"cache health is not current: {health.State} {health.Reason}");
            Require(coldStarted.Elapsed >= TimeSpan.Zero && warmStarted.Elapsed >= TimeSpan.Zero, "timing capture failed");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task CompactDependencyIndexAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("dependency-index-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            string dependencyIndexPath;
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var dependencyProgress = new List<ProgressUpdate>();
                var handle = await sessions.OpenAsync(
                    new OpenArchiveRequest(fixture.Root),
                    CancellationToken.None,
                    update =>
                    {
                        if (update.Phase.StartsWith("dependency_index_", StringComparison.Ordinal))
                        {
                            dependencyProgress.Add(update);
                        }
                        return Task.CompletedTask;
                    }).ConfigureAwait(false);
                Require(
                    dependencyProgress.Count == 0,
                    "cold open reported dependency-index progress, so it waited on a build it should defer");
                var session = sessions.GetRequired(handle.SessionId);
                dependencyIndexPath = Path.Combine(session.GenerationPath, "archive.adi");
                Require(!File.Exists(Path.Combine(session.GenerationPath, "lookups.bin")), "cold open eagerly published the general lookup maps");
                var lookup = new ArchiveLookupService(sessions, cache, native);
                await lookup.WarmAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
                Require(
                    File.Exists(dependencyIndexPath),
                    "the deferred dependency index was not published by the time warmup completed");
                var facets = await lookup.FacetsAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
                Require(facets.Extensions.Any(static facet => facet.Key == ".dds" && facet.Count == 1), "mapped dependency facets changed");
                Require(!File.Exists(Path.Combine(session.GenerationPath, "lookups.bin")), "dependency warmup reconstructed the general lookup maps");
            }

            // A consumer that arrives while the background build is still running
            // must get the finished index, not a missing one.
            File.Delete(dependencyIndexPath);
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var handle = await sessions.OpenAsync(
                    new OpenArchiveRequest(fixture.Root),
                    CancellationToken.None).ConfigureAwait(false);
                Require(handle.CacheHit, "a missing dependency index forced the base generation to rebuild");
                var lookup = new ArchiveLookupService(sessions, cache, native);
                var facets = await lookup.FacetsAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
                Require(
                    facets.Extensions.Any(static facet => facet.Key == ".dds" && facet.Count == 1),
                    "facets requested during a deferred build did not wait for it");
                Require(File.Exists(dependencyIndexPath), "a waited-on deferred build did not publish its index");
            }

            var generationPath = Path.GetDirectoryName(dependencyIndexPath)!;
            var rootCachePath = Directory.GetParent(generationPath)!.Parent!.FullName;
            var currentPath = Path.Combine(rootCachePath, "current.json");
            var currentPointer = await File.ReadAllTextAsync(currentPath).ConfigureAwait(false);
            // A derived index that cannot be written no longer fails the archive
            // open; browsing stays available and the failure reaches the consumer
            // that needed the index. Once the lock clears, the next consumer retries.
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var lookup = new ArchiveLookupService(sessions, cache, native);
                string sessionId;
                using (new FileStream(dependencyIndexPath, FileMode.Open, FileAccess.Read, FileShare.None))
                {
                    var handle = await sessions.OpenAsync(
                        new OpenArchiveRequest(fixture.Root),
                        CancellationToken.None).ConfigureAwait(false);
                    sessionId = handle.SessionId;
                    Require(handle.CacheHit, "a locked derived index blocked base generation reuse");
                    Require(File.Exists(dependencyIndexPath), "secondary index access failure quarantined the base generation");
                    Require(
                        await File.ReadAllTextAsync(currentPath).ConfigureAwait(false) == currentPointer,
                        "secondary index access failure replaced the current base generation");
                    Require(
                        await CaptureAsync(() => lookup.FacetsAsync(sessionId, CancellationToken.None)).ConfigureAwait(false) is not null,
                        "a derived index that could not be written did not surface its failure to the consumer");
                }
                var facets = await lookup.FacetsAsync(sessionId, CancellationToken.None).ConfigureAwait(false);
                Require(
                    facets.Extensions.Any(static facet => facet.Key == ".dds" && facet.Count == 1),
                    "a dependency index that failed while locked was not retried after the lock cleared");
            }

            await File.WriteAllTextAsync(dependencyIndexPath, "damaged").ConfigureAwait(false);
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var reopened = await sessions.OpenAsync(
                    new OpenArchiveRequest(fixture.Root),
                    CancellationToken.None).ConfigureAwait(false);
                Require(reopened.CacheHit, "damaged derived dependency index prevented base generation reuse");
                var lookup = new ArchiveLookupService(sessions, cache, native);
                await lookup.WarmAsync(reopened.SessionId, CancellationToken.None).ConfigureAwait(false);
                Require(new FileInfo(dependencyIndexPath).Length > 80, "damaged dependency index was not rebuilt");
            }

            // Closing a session mid-build must cancel it and leave nothing partial
            // or half-written behind.
            File.Delete(dependencyIndexPath);
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var handle = await sessions.OpenAsync(
                    new OpenArchiveRequest(fixture.Root),
                    CancellationToken.None).ConfigureAwait(false);
                Require(sessions.Close(handle.SessionId), "session close did not release the deferred build");
                Require(
                    !Directory.EnumerateFiles(generationPath, ".archive.adi.*.tmp").Any(),
                    "a closed session left dependency-index staging files behind");
                Require(
                    !File.Exists(dependencyIndexPath) || new FileInfo(dependencyIndexPath).Length > 80,
                    "a closed session published a partial dependency index");
            }

            File.Delete(dependencyIndexPath);
            using (var sessions = new ArchiveSessionManager(native, cache))
            {
                var recovered = await sessions.OpenAsync(
                    new OpenArchiveRequest(fixture.Root),
                    CancellationToken.None).ConfigureAwait(false);
                var lookup = new ArchiveLookupService(sessions, cache, native);
                await lookup.WarmAsync(recovered.SessionId, CancellationToken.None).ConfigureAwait(false);
                Require(recovered.CacheHit, "the base generation was rebuilt instead of reused after a cancelled derived build");
                Require(File.Exists(dependencyIndexPath), "dependency index did not recover after cancellation");
            }
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task QueryLookupSearchPrepareExportAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("operations-cache");
        var exportRoot = fixture.OutputRoot;
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var sessionHandle = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var queries = new ArchiveQueryService(sessions);
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var names = new ArchiveNameIndexService(sessions, cache, native);
            var query = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId),
                generation: 7,
                CancellationToken.None).ConfigureAwait(false);
            Require(query.TotalMatches == 4, "unfiltered query count changed");
            var page = queries.FetchPage(sessionHandle.SessionId, new FetchPageRequest(query.QueryId, 0, 2));
            Require(page.Rows.Count == 2 && page.Generation == 7, "paged query result is invalid");
            Require(page.Rows[0].Path == "binary/blob.bin", "path ordering changed");
            var nameSortedQuery = await queries.CreateAsync(
                new ArchiveQuery(
                    sessionHandle.SessionId,
                    SortField: ArchiveSortField.Name,
                    SortActive: true),
                generation: 8,
                CancellationToken.None).ConfigureAwait(false);
            var nameSortedPage = queries.FetchPage(
                sessionHandle.SessionId,
                new FetchPageRequest(nameSortedQuery.QueryId, PageSize: 16));
            Require(
                nameSortedPage.Rows.Select(static row => row.Name).SequenceEqual(
                    ["blob.bin", "hello.txt", "sample.material", "test.dds"]),
                "active natural-name sort changed");
            var firstChildren = queries.FetchChildren(
                sessionHandle.SessionId,
                new ArchiveChildrenRequest(query.QueryId, null, null, Limit: 2));
            Require(
                firstChildren.Children.Count == 2 &&
                firstChildren.TotalChildren == 4 &&
                firstChildren.NextOffset == 2 &&
                firstChildren.Truncated,
                "first folder-child page is invalid");
            var secondChildren = queries.FetchChildren(
                sessionHandle.SessionId,
                new ArchiveChildrenRequest(query.QueryId, null, null, Limit: 2, Offset: 2));
            Require(
                secondChildren.Children.Count == 2 &&
                secondChildren.Offset == 2 &&
                secondChildren.NextOffset is null &&
                !secondChildren.Truncated,
                "folder-child continuation page is invalid");

            var structureRoot = queries.FetchChildren(
                sessionHandle.SessionId,
                new ArchiveChildrenRequest(
                    string.Empty,
                    null,
                    null,
                    IncludePackageRoot: true));
            Require(
                structureRoot.Children is [{ Key: "base", IsFolder: true, MatchCount: 4 }],
                "package-root structure children changed");
            var structurePackage = queries.FetchChildren(
                sessionHandle.SessionId,
                new ArchiveChildrenRequest(
                    string.Empty,
                    "base",
                    null,
                    IncludePackageRoot: true));
            Require(
                structurePackage.Children.Count == 4 &&
                structurePackage.Children.All(static child => child.IsFolder) &&
                structurePackage.Children.Select(static child => child.Key).SequenceEqual(
                    ["base/binary", "base/materials", "base/text", "base/texture"]),
                "package-folder structure children changed");
            using (var cancelledChildren = new CancellationTokenSource())
            {
                cancelledChildren.Cancel();
                Expect<OperationCanceledException>(
                    () => queries.FetchChildren(
                        sessionHandle.SessionId,
                        new ArchiveChildrenRequest(string.Empty, null, null, IncludePackageRoot: true),
                        cancelledChildren.Token));
            }

            var materialQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId, Extensions: [".material"]),
                generation: 9,
                CancellationToken.None).ConfigureAwait(false);
            var materialPage = queries.FetchPage(sessionHandle.SessionId, new FetchPageRequest(materialQuery.QueryId));
            Require(materialPage.TotalMatches == 1 && materialPage.Rows[0].Path == "materials/sample.material", "extension filter changed");

            var excludeQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId, ExcludeText: "blob;hello"),
                generation: 10,
                CancellationToken.None).ConfigureAwait(false);
            Require(excludeQuery.TotalMatches == 2, "semicolon exclude patterns changed");
            var packageQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId, Packages: [page.Rows[0].Package[..4]]),
                generation: 11,
                CancellationToken.None).ConfigureAwait(false);
            Require(packageQuery.TotalMatches == 4, "package substring filter changed");
            var technicalQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId, TechnicalSuffixes: ["*test.dds"]),
                generation: 12,
                CancellationToken.None).ConfigureAwait(false);
            Require(technicalQuery.TotalMatches == 3, "technical-suffix exclusion changed");

            await lookup.WarmAsync(sessionHandle.SessionId, CancellationToken.None).ConfigureAwait(false);
            var generationPath = sessions.GetRequired(sessionHandle.SessionId).GenerationPath;
            var exact = await lookup.ResolveAsync(
                new ArchiveLookupRequest(
                    sessionHandle.SessionId,
                    ArchiveLookupKind.ExactPaths,
                    Values: ["text/hello.txt"]),
                CancellationToken.None).ConfigureAwait(false);
            Require(exact.TotalMatches == 1 && exact.Entries[0].EntryId == 2, "exact-path lookup changed");
            var selectionPosition = await lookup.ResolveAsync(
                new ArchiveLookupRequest(
                    sessionHandle.SessionId,
                    ArchiveLookupKind.Identities,
                    Identities: [page.Rows[1].Identity],
                    QueryId: technicalQuery.QueryId),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                selectionPosition.Entries.Count == 1 &&
                selectionPosition.QueryRows is [1],
                "durable selection query position changed");
            var facets = await lookup.FacetsAsync(sessionHandle.SessionId, CancellationToken.None).ConfigureAwait(false);
            Require(facets.Extensions.Any(static facet => facet.Key == ".txt" && facet.Count == 1), "extension facets changed");
            var basename = await lookup.ResolveAsync(
                new ArchiveLookupRequest(
                    sessionHandle.SessionId,
                    ArchiveLookupKind.Basenames,
                    Values: ["test.dds"]),
                CancellationToken.None).ConfigureAwait(false);
            Require(basename.TotalMatches == 1 && basename.Entries[0].EntryId == 3, "compact basename lookup changed");
            Require(
                !File.Exists(Path.Combine(generationPath, "lookups.bin")),
                "targeted path or selection lookup reconstructed the general lookup maps");
            var byExtension = await lookup.ResolveAsync(
                new ArchiveLookupRequest(
                    sessionHandle.SessionId,
                    ArchiveLookupKind.Extensions,
                    Values: [".txt"]),
                CancellationToken.None).ConfigureAwait(false);
            Require(byExtension.TotalMatches == 1, "general extension lookup changed");
            Require(File.Exists(Path.Combine(generationPath, "lookups.bin")), "lazy general lookup index was not published");

            var unavailableNames = await names.WarmAsync(
                sessionHandle.SessionId,
                CancellationToken.None).ConfigureAwait(false);
            Require(!unavailableNames.IsAvailable, "name index fabricated availability without archive item tables");
            Require(File.Exists(Path.Combine(generationPath, "names.bin")), "name index was not published");

            var searchBatches = new List<ArchiveTextSearchBatch>();
            var search = new ArchiveTextSearchService(sessions, native);
            var finalSearch = await search.SearchAsync(
                new ArchiveTextSearchRequest(sessionHandle.SessionId, "Crimson", BatchSize: 1),
                batch =>
                {
                    searchBatches.Add(batch);
                    return Task.CompletedTask;
                },
                CancellationToken.None).ConfigureAwait(false);
            var searchMatches = searchBatches.SelectMany(static batch => batch.Matches).ToArray();
            Require(finalSearch.IsFinal && searchMatches.Length == 1, "archive text search result changed");
            Require(searchMatches[0].Path == "text/hello.txt" && searchMatches[0].Line == 1, "text match location changed");
            Require(searchMatches[0].Package == "base/0.pamt", "text match package label changed");
            // "Hello Crimson\nline 2": the second match counts its line from the first one.
            var everyE = await search.SearchAsync(
                new ArchiveTextSearchRequest(sessionHandle.SessionId, "e", Extensions: [".txt"], PathFilter: "text/"),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(
                everyE.Matches.Select(static match => (match.Line, match.Column)).SequenceEqual([(1, 2), (2, 4)]),
                "text match positions changed: " + string.Join(", ", everyE.Matches.Select(static match => $"{match.Line}:{match.Column}")));
            var firstE = await search.SearchAsync(
                new ArchiveTextSearchRequest(sessionHandle.SessionId, "e", Extensions: [".txt"], PathFilter: "text/", MaximumMatches: 1),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(firstE.LimitReached && firstE.Matches.Count == 1, "text search did not stop at its match limit");

            // Text search skips binary files; byte search reads them as stored.
            var rawQuery = "\u0002\u0003\u0004";
            var textOnly = await search.SearchAsync(
                new ArchiveTextSearchRequest(sessionHandle.SessionId, rawQuery, CaseSensitive: true, Extensions: [".bin"]),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(textOnly.FilesScanned == 1 && textOnly.FilesMatched == 0, "text search started reading binary files");
            var byteBatches = new List<ArchiveTextSearchBatch>();
            var rawSearch = await search.SearchAsync(
                new ArchiveTextSearchRequest(
                    sessionHandle.SessionId, rawQuery, CaseSensitive: true, Extensions: [".bin"], BatchSize: 1, MatchBytes: true),
                batch =>
                {
                    byteBatches.Add(batch);
                    return Task.CompletedTask;
                },
                CancellationToken.None).ConfigureAwait(false);
            var byteMatches = byteBatches.SelectMany(static batch => batch.Matches).ToArray();
            Require(
                rawSearch.IsFinal && rawSearch.FilesMatched == 1 && byteMatches.Length == 1
                && byteMatches[0].Path == "binary/blob.bin" && byteMatches[0].Column == 3,
                "byte search did not find raw bytes in a binary file: "
                + $"scanned={rawSearch.FilesScanned} matched={rawSearch.FilesMatched} "
                + string.Join(", ", byteMatches.Select(static match => $"{match.Path}@{match.Column}"))
                + " warnings=" + string.Join("; ", rawSearch.Warnings));
            var caseless = await search.SearchAsync(
                new ArchiveTextSearchRequest(sessionHandle.SessionId, "CRIMSON", Extensions: [".txt", ".bin"], MatchBytes: true),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(caseless.FilesScanned == 2 && caseless.FilesMatched == 1, "byte search is not case-insensitive by default");

            var preparation = new ArchiveEntryPreparationService(sessions, native);
            var prepared = await preparation.PrepareAsync(
                new PrepareEntryRequest(sessionHandle.SessionId, 2),
                CancellationToken.None).ConfigureAwait(false);
            Require(await File.ReadAllTextAsync(prepared.PreparedPath).ConfigureAwait(false) == "Hello Crimson\nline 2", "prepared bytes changed");
            var preparedSource = sessions.GetRequired(sessionHandle.SessionId).ReadEntry(2);
            var sourceTimestamp = File.GetLastWriteTimeUtc(preparedSource.PazFile);
            var originalRaw = new byte[checked((int)preparedSource.StoredSize)];
            await using (var source = new FileStream(
                preparedSource.PazFile,
                FileMode.Open,
                FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete))
            {
                source.Seek(preparedSource.Offset, SeekOrigin.Begin);
                await source.ReadExactlyAsync(originalRaw).ConfigureAwait(false);
            }
            try
            {
                var mutatedRaw = (byte[])originalRaw.Clone();
                mutatedRaw[0] = (byte)'J';
                await using (var source = new FileStream(
                    preparedSource.PazFile,
                    FileMode.Open,
                    FileAccess.Write,
                    FileShare.Read))
                {
                    source.Seek(preparedSource.Offset, SeekOrigin.Begin);
                    await source.WriteAsync(mutatedRaw).ConfigureAwait(false);
                    await source.FlushAsync().ConfigureAwait(false);
                    source.Flush(flushToDisk: true);
                }
                File.SetLastWriteTimeUtc(preparedSource.PazFile, sourceTimestamp);
                var mutatedPrepared = await preparation.PrepareAsync(
                    new PrepareEntryRequest(sessionHandle.SessionId, 2),
                    CancellationToken.None).ConfigureAwait(false);
                Require(
                    mutatedPrepared.PreparedPath != prepared.PreparedPath &&
                    mutatedPrepared.Sha256 != prepared.Sha256 &&
                    await File.ReadAllTextAsync(mutatedPrepared.PreparedPath).ConfigureAwait(false) == "Jello Crimson\nline 2",
                    "same-size same-timestamp source mutation reused stale prepared bytes");
            }
            finally
            {
                await using (var source = new FileStream(
                    preparedSource.PazFile,
                    FileMode.Open,
                    FileAccess.Write,
                    FileShare.Read))
                {
                    source.Seek(preparedSource.Offset, SeekOrigin.Begin);
                    await source.WriteAsync(originalRaw).ConfigureAwait(false);
                    await source.FlushAsync().ConfigureAwait(false);
                    source.Flush(flushToDisk: true);
                }
                File.SetLastWriteTimeUtc(preparedSource.PazFile, sourceTimestamp);
            }
            var preparedBatch = await preparation.PrepareManyAsync(
                new PrepareEntriesRequest(sessionHandle.SessionId, [1, 2]),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                preparedBatch.Requested == 2 && preparedBatch.Prepared == 2 &&
                preparedBatch.Items.Select(static item => item.Entry.EntryId).SequenceEqual([1L, 2L]),
                "bounded prepare batch changed");
            Require(
                preparedBatch.TotalBytes == preparedBatch.Items.Sum(static item => item.Size),
                "bounded prepare batch byte total changed");
            var wholePaz = await File.ReadAllBytesAsync(preparedSource.PazFile).ConfigureAwait(false);
            try
            {
                // Entry 2 now ends outside its archive file.
                await File.WriteAllBytesAsync(
                    preparedSource.PazFile, wholePaz[..checked((int)preparedSource.Offset + 1)]).ConfigureAwait(false);
                var tolerant = await preparation.PrepareManyAsync(
                    new PrepareEntriesRequest(sessionHandle.SessionId, [2], AllowUnreadable: true),
                    CancellationToken.None).ConfigureAwait(false);
                Require(
                    tolerant.Requested == 1 && tolerant.Prepared == 0 && tolerant.Unreadable is [{ EntryId: 2, Path: "text/hello.txt" }],
                    "an unreadable file was not reported beside the prepared ones");
                var named = false;
                try
                {
                    await preparation.PrepareManyAsync(
                        new PrepareEntriesRequest(sessionHandle.SessionId, [2]), CancellationToken.None).ConfigureAwait(false);
                }
                catch (InvalidDataException exception)
                {
                    named = exception.Message.StartsWith("text/hello.txt: ", StringComparison.Ordinal);
                }
                Require(named, "a failed prepare batch did not name its file");
            }
            finally
            {
                await File.WriteAllBytesAsync(preparedSource.PazFile, wholePaz).ConfigureAwait(false);
                File.SetLastWriteTimeUtc(preparedSource.PazFile, sourceTimestamp);
            }

            var exports = new ArchiveExportService(sessions, queries, lookup, native);
            var exported = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Query,
                    exportRoot,
                    QueryId: materialQuery.QueryId,
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite),
                CancellationToken.None).ConfigureAwait(false);
            Require(exported.Exported == 1 && !exported.Cancelled, "query-token export failed");
            var materialPath = Path.Combine(exportRoot, "materials", "sample.material");
            Require(await File.ReadAllTextAsync(materialPath).ConfigureAwait(false) == "material alpha", "exported decoded bytes changed");
            // Skipping the per-file flush changes durability only, never the files written.
            var unflushedRoot = Path.Combine(exportRoot, "unflushed-export");
            var unflushed = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Query,
                    unflushedRoot,
                    QueryId: materialQuery.QueryId,
                    FlushToDisk: false),
                CancellationToken.None).ConfigureAwait(false);
            Require(unflushed.Exported == 1 && !unflushed.Cancelled, "unflushed export failed");
            var unflushedBytes = await File.ReadAllBytesAsync(Path.Combine(unflushedRoot, "materials", "sample.material")).ConfigureAwait(false);
            var flushedBytes = await File.ReadAllBytesAsync(materialPath).ConfigureAwait(false);
            Require(unflushedBytes.AsSpan().SequenceEqual(flushedBytes), "unflushed export wrote different bytes");
            var structureQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId, Folder: "base/text"),
                generation: 13,
                CancellationToken.None).ConfigureAwait(false);
            Require(structureQuery.TotalMatches == 1, "package-aware structure filter changed");
            await File.WriteAllTextAsync(materialPath, "preserve me").ConfigureAwait(false);
            var cancelled = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.EntryIds,
                    exportRoot,
                    EntryIds: [1],
                    CollisionPolicy: ArchiveExportCollisionPolicy.Cancel),
                CancellationToken.None).ConfigureAwait(false);
            Require(cancelled.Cancelled, "collision cancellation was not reported");
            Require(await File.ReadAllTextAsync(materialPath).ConfigureAwait(false) == "preserve me", "cancelled export changed its destination");

            var renameRoot = Path.Combine(exportRoot, "rename-export");
            var existingPackageMaterial = Path.Combine(renameRoot, "base", "materials", "sample.material");
            Directory.CreateDirectory(Path.GetDirectoryName(existingPackageMaterial)!);
            await File.WriteAllTextAsync(existingPackageMaterial, "keep existing").ConfigureAwait(false);
            var existingManifest = Path.Combine(renameRoot, "cdmw-export-manifest.json");
            await File.WriteAllTextAsync(existingManifest, "keep manifest").ConfigureAwait(false);
            var renamed = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.EntryIds,
                    renameRoot,
                    EntryIds: [materialPage.Rows[0].EntryId],
                    CollisionPolicy: ArchiveExportCollisionPolicy.Rename,
                    IncludePackageRoot: true),
                CancellationToken.None).ConfigureAwait(false);
            Require(renamed.Exported == 1 && renamed.Items.Single().Status == "renamed", "rename collision policy changed");
            Require(
                await File.ReadAllTextAsync(Path.Combine(renameRoot, "base", "materials", "sample_2.material")).ConfigureAwait(false) == "material alpha",
                "renamed package-root export bytes changed");
            Require(
                await File.ReadAllTextAsync(existingPackageMaterial).ConfigureAwait(false) == "keep existing",
                "rename export overwrote its collision target");
            Require(
                renamed.ManifestPath == Path.Combine(renameRoot, "cdmw-export-manifest_2.json") &&
                File.Exists(renamed.ManifestPath) &&
                await File.ReadAllTextAsync(existingManifest).ConfigureAwait(false) == "keep manifest",
                "rename export manifest collision handling changed");

            var folderRoot = Path.Combine(exportRoot, "folder-export");
            var folderExport = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Folder,
                    folderRoot,
                    QueryId: structureQuery.QueryId,
                    FolderPath: "base",
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite,
                    IncludePackageRoot: true),
                CancellationToken.None).ConfigureAwait(false);
            Require(folderExport.Exported == 1, "folder export selection changed");
            Require(
                await File.ReadAllTextAsync(Path.Combine(folderRoot, "base", "text", "hello.txt")).ConfigureAwait(false) == "Hello Crimson\nline 2",
                "folder export package layout changed");

            // The browser's folder tree names entry paths, not package-root paths, and
            // matching only the latter exported nothing for every folder it can name.
            var entryPathRoot = Path.Combine(exportRoot, "entry-path-folder-export");
            var entryPathExport = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Folder,
                    entryPathRoot,
                    FolderPath: "text",
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite,
                    IncludePackageRoot: false),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                entryPathExport.Exported == 1,
                $"entry-path folder export resolved {entryPathExport.Exported} files, expected 1");
            Require(
                await File.ReadAllTextAsync(Path.Combine(entryPathRoot, "text", "hello.txt")).ConfigureAwait(false) == "Hello Crimson\nline 2",
                "entry-path folder export layout changed");
            var packageNameAsEntryPath = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Folder,
                    Path.Combine(exportRoot, "wrong-namespace-export"),
                    FolderPath: "base",
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite,
                    IncludePackageRoot: false),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                packageNameAsEntryPath.Exported == 0,
                "an entry-path folder export matched a package-root folder name");

            var familyRoot = Path.Combine(exportRoot, "family-export");
            var familyExport = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.Family,
                    familyRoot,
                    FamilyEntryId: materialPage.Rows[0].EntryId,
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite),
                CancellationToken.None).ConfigureAwait(false);
            Require(familyExport.Exported >= 1, "family export selection changed");
            Require(File.Exists(Path.Combine(familyRoot, "materials", "sample.material")), "family export omitted its seed");

            var replaceRoot = Path.Combine(exportRoot, "replace-export");
            Directory.CreateDirectory(replaceRoot);
            await File.WriteAllTextAsync(Path.Combine(replaceRoot, "stale.txt"), "stale").ConfigureAwait(false);
            var replaced = await exports.ExportAsync(
                new ArchiveExportRequest(
                    sessionHandle.SessionId,
                    ArchiveExportSelectionKind.EntryIds,
                    replaceRoot,
                    EntryIds: [prepared.Entry.EntryId],
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite,
                    IncludePackageRoot: true,
                    ReplaceDestination: true),
                CancellationToken.None).ConfigureAwait(false);
            Require(replaced.Exported == 1 && !File.Exists(Path.Combine(replaceRoot, "stale.txt")), "replace-destination export changed");
            Require(
                await File.ReadAllTextAsync(Path.Combine(replaceRoot, "base", "text", "hello.txt")).ConfigureAwait(false) == "Hello Crimson\nline 2",
                "replace-destination export bytes changed");

            var cancellationRoot = Path.Combine(exportRoot, "cancelled-export");
            Directory.CreateDirectory(cancellationRoot);
            var cancellationMarker = Path.Combine(cancellationRoot, "keep.txt");
            await File.WriteAllTextAsync(cancellationMarker, "keep destination").ConfigureAwait(false);
            var cancellationQuery = await queries.CreateAsync(
                new ArchiveQuery(sessionHandle.SessionId),
                generation: 19,
                CancellationToken.None).ConfigureAwait(false);
            using var exportCancellation = new CancellationTokenSource();
            var cancellationObserved = false;
            try
            {
                _ = await exports.ExportAsync(
                    new ArchiveExportRequest(
                        sessionHandle.SessionId,
                        ArchiveExportSelectionKind.Query,
                        cancellationRoot,
                        QueryId: cancellationQuery.QueryId,
                        CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite,
                        IncludePackageRoot: true,
                        ReplaceDestination: true),
                    exportCancellation.Token,
                    update =>
                    {
                        if (update.Phase == "export_publish")
                        {
                            exportCancellation.Cancel();
                        }
                        return Task.CompletedTask;
                    }).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                cancellationObserved = true;
            }
            Require(cancellationObserved, "export cancellation was not observed");
            Require(
                Directory.GetFiles(cancellationRoot, "*", SearchOption.AllDirectories) is [var onlyFile] &&
                onlyFile.Equals(cancellationMarker, StringComparison.OrdinalIgnoreCase) &&
                await File.ReadAllTextAsync(cancellationMarker).ConfigureAwait(false) == "keep destination",
                "cancelled export changed its previous destination");
            Require(
                !Directory.EnumerateFileSystemEntries(exportRoot, ".cancelled-export.cdmw-*").Any(),
                "cancelled export left a staging directory");

            for (var generation = 20; generation < 25; generation++)
            {
                _ = await queries.CreateAsync(
                    new ArchiveQuery(sessionHandle.SessionId, MinimumSize: generation),
                    generation,
                    CancellationToken.None).ConfigureAwait(false);
            }
            Expect<KeyNotFoundException>(() => queries.FetchPage(sessionHandle.SessionId, new FetchPageRequest(query.QueryId)));
        }
        finally
        {
            DeleteDirectory(cacheRoot);
            DeleteDirectory(exportRoot);
        }
    }

    private static async Task PreviewNpcArmourRigsAsync()
    {
        // NPC equipment ships no PAB and its prefabs name none. The bounded preview
        // set must carry the player rig of the NPC's race, and for orc, dwarf and
        // goblin families the player body descriptor that names a human rig, or a
        // rigged export of the piece has nothing to verify its palette against.
        await using var fixture = await SyntheticArchiveFixture.CreateNpcArmourRigsAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("preview-npc-rigs-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var entries = Enumerable.Range(0, checked((int)handle.EntryCount)).Select(index => session.ReadEntry(index)).ToArray();
            async Task<HashSet<string>> SetOf(string stem)
            {
                var piece = entries.Single(entry => entry.Path.EndsWith($"/{stem}.pac", StringComparison.Ordinal));
                var association = await lookup.FindAssociationCandidatesAsync(
                    new ArchiveAssociationRequest(handle.SessionId, piece.EntryId, 128, ArchiveAssociationPurpose.Preview),
                    CancellationToken.None).ConfigureAwait(false);
                Require(!association.Truncated, $"{stem} preview set was truncated");
                return association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.Ordinal);
            }
            const string phm = "character/model/1_pc/1_phm/phm_01.pab";
            const string phw = "character/model/1_pc/2_phw/phw_01.pab";
            const string ppdm = "character/model/1_pc/19_ppdm/ppdm_01.pab";

            var human = await SetOf("cd_nhm_00_so_ub_10335").ConfigureAwait(false);
            Require(human.Contains(phm) && !human.Contains(phw) && !human.Contains(ppdm)
                && human.Contains("character/prefab/1_pc/01_phm/nude/phm_00_nude_00_0001.prefabdata_xml"),
                "human NPC armour lost the human male rig or took another race's");

            var orc = await SetOf("cd_nom_00_so_ub_00001").ConfigureAwait(false);
            Require(orc.Contains(phm) && !orc.Contains(phw)
                && orc.Contains("character/prefab/1_pc/05_pom/nude/pom_00_nude_00_0001.prefabdata_xml"),
                "orc NPC armour lost the rig its player family's body descriptor names");

            var dwarfWoman = await SetOf("cd_ndw_00_so_ub_00001").ConfigureAwait(false);
            Require(dwarfWoman.Contains(phw) && !dwarfWoman.Contains(phm)
                && dwarfWoman.Contains("character/prefab/1_pc/08_pdw/nude/cd_pdw_00_nude_00_0001.prefabdata_xml"),
                "dwarf woman NPC armour lost the rig its player family's body descriptor names");

            var tallWoman = await SetOf("cd_ntw_00_so_ub_10001").ConfigureAwait(false);
            Require(tallWoman.Contains(phw) && !tallWoman.Contains(phm)
                && tallWoman.Contains("character/prefab/1_pc/02_phw/nude/phw_00_nude_00_0001.prefabdata_xml"),
                "tall woman NPC armour lost the human female rig");

            var demon = await SetOf("cd_ndem_00_so_ub_20003").ConfigureAwait(false);
            Require(demon.Contains(phm) && demon.Contains(ppdm) && !demon.Contains(phw)
                && demon.Contains("character/prefab/1_pc/01_phm/nude/phm_00_nude_00_0001.prefabdata_xml"),
                "demon NPC armour lost the human male or demon rig");

            var unknown = await SetOf("cd_nxx_00_so_ub_00001").ConfigureAwait(false);
            Require(!unknown.Contains(phm) && !unknown.Contains(phw) && !unknown.Any(static path => path.Contains("/nude/")),
                "an NPC family with no player family took an unrelated rig");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task PreviewBossOutfitRigAsync()
    {
        // A humanoid boss's outfit pieces name no skeleton. The bounded preview set must
        // carry the rig the character's own nude prefab names, and nothing else of its body.
        await using var fixture = await SyntheticArchiveFixture.CreateBossOutfitRigAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("preview-boss-rig-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var entries = Enumerable.Range(0, checked((int)handle.EntryCount)).Select(index => session.ReadEntry(index)).ToArray();
            async Task<HashSet<string>> SetOf(string stem)
            {
                var piece = entries.Single(entry => entry.Path.EndsWith($"/{stem}.pac", StringComparison.Ordinal));
                var association = await lookup.FindAssociationCandidatesAsync(
                    new ArchiveAssociationRequest(handle.SessionId, piece.EntryId, 128, ArchiveAssociationPurpose.Preview),
                    CancellationToken.None).ConfigureAwait(false);
                Require(!association.Truncated, $"{stem} preview set was truncated");
                return association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.Ordinal);
            }

            var belt = await SetOf("cd_m0001_00_duke_cloak_0001_sub01").ConfigureAwait(false);
            Require(belt.Contains("character/model/1_pc/1_phm/phm_01.pab")
                && belt.Contains("character/prefab/2_mon/cd_m0001_00_twofeet/cd_m0001_00_duke/cd_m0001_00_duke_nude_0001.prefabdata_xml"),
                "a boss's outfit piece lost the rig its character's nude prefab names");
            Require(!belt.Contains("character/model/1_pc/2_phw/phw_01.pab")
                && !belt.Any(static path => path.EndsWith("_nude_0001.pac", StringComparison.Ordinal)),
                "a boss's outfit piece took an unrelated rig or the character's body");

            var witch = await SetOf("cd_m0001_00_witch_cloak_0001").ConfigureAwait(false);
            Require(!witch.Any(static path => path.Contains("phm_01") || path.Contains("_nude_")),
                "a character without a nude prefab took another character's rig");

            var fairy = await SetOf("cd_m0001_00_fairy_cloak_0001").ConfigureAwait(false);
            Require(fairy.Any(static path => path.EndsWith("/cd_m0001_00_fairy.pab", StringComparison.Ordinal))
                && !fairy.Contains("character/model/1_pc/1_phm/phm_01.pab"),
                "a character with a rig of its own took another one beside it");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task PreviewAssociationAndPrepareBatchAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAssociatedAssetsAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("preview-association-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var selected = Enumerable.Range(0, checked((int)handle.EntryCount))
                .Select(index => session.ReadEntry(index))
                .Single(static entry => entry.Path == "character/model/hero.pac");
            var lookup = new ArchiveLookupService(sessions, cache, native);
            foreach (var family in new[] { "phw", "phm" })
            {
                var npcArmor = Enumerable.Range(0, checked((int)handle.EntryCount))
                    .Select(index => session.ReadEntry(index))
                    .Single(entry => entry.Path.EndsWith($"cd_m0001_00_so_{family}_ub_22002.pac", StringComparison.OrdinalIgnoreCase));
                var npcAssociation = await lookup.FindAssociationCandidatesAsync(
                    new ArchiveAssociationRequest(handle.SessionId, npcArmor.EntryId, 128, ArchiveAssociationPurpose.Preview),
                    CancellationToken.None).ConfigureAwait(false);
                Require(npcAssociation.Candidates.Any(entry => entry.Path.EndsWith($"/{family}_01.pab", StringComparison.OrdinalIgnoreCase))
                    && !npcAssociation.Truncated, $"NPC {family} armor must retain its player rig dependency.");
            }
            var association = await lookup.FindAssociationCandidatesAsync(
                new ArchiveAssociationRequest(
                    handle.SessionId,
                    selected.EntryId,
                    128,
                    ArchiveAssociationPurpose.Preview),
                CancellationToken.None).ConfigureAwait(false);
            var paths = association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
            Require(
                paths.SetEquals(
                [
                    "character/modelproperty/hero.pac_xml",
                    "character/texture/hero_body_d.dds",
                    "character/texture/hero_body.dds",
                    "character/texture/hero_body_n.dds",
                    "character/texture/cd_hero_embedded.dds",
                    "character/physics/hero.hkx",
                    "character/model/hero.meshinfo",
                    "character/model/hero.prefab",
                    "character/model/hero_underwear.pac",
                    "character/identityskeleton.pab",
                    "character/texture/hero_fallback.dds",
                    "character/texture/hero_response.dds",
                    "character/texture/hero_response_sp.dds",
                ]),
                "preview association did not preserve the bounded semantic dependency set");
            Require(
                !paths.Contains("unrelated/other.dds")
                && !paths.Contains("character/model/not_a_reference.H")
                && !association.Truncated,
                "preview association included unrelated rows");
            Require(
                File.Exists(Path.Combine(session.GenerationPath, "archive.adi")) &&
                !File.Exists(Path.Combine(session.GenerationPath, "lookups.bin")),
                "preview association reconstructed the eager general lookup maps");

            var damian = Enumerable.Range(0, checked((int)handle.EntryCount))
                .Select(index => session.ReadEntry(index))
                .Single(static entry => entry.Path == "character/model/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pac");
            var appearanceAssociation = await lookup.FindAssociationCandidatesAsync(
                new ArchiveAssociationRequest(
                    handle.SessionId,
                    damian.EntryId,
                    128,
                    ArchiveAssociationPurpose.Preview),
                CancellationToken.None).ConfigureAwait(false);
            var appearancePaths = appearanceAssociation.Candidates
                .Select(static entry => entry.Path)
                .ToHashSet(StringComparer.OrdinalIgnoreCase);
            Require(
                appearancePaths.Contains("character/prefab/1_pc/02_phw/head/head/cd_phw_00_head_00_0111.prefabdata_xml")
                && appearancePaths.Contains("character/binary/skeletonvariation/1_pc/2_phw/head/head/cd_phw_00_head_00_0111.pabc")
                && appearancePaths.Contains("character/model/1_pc/2_phw/phw_damian.pamt")
                && appearancePaths.Contains("character/model/1_pc/2_phw/phw_01.pab")
                && !appearanceAssociation.Truncated,
                "character preview association did not include its descriptor, PAB, PABC and PAMT appearance chain");
            Require(
                appearancePaths.Contains("character/model/1_pc/2_phw/head/eye/head_companion_eye.pac")
                && appearancePaths.Contains("character/model/1_pc/2_phw/head/eye/head_companion_eye.pac_xml")
                && appearancePaths.Contains("character/texture/head_companion_eye.dds"),
                "head preview did not follow its declared eye companion through its material sidecar to DDS");

            var sharedRigHead = Enumerable.Range(0, checked((int)handle.EntryCount)).Select(index => session.ReadEntry(index))
                .Single(static entry => entry.Path.EndsWith("cd_pgm_00_head_00_0004.pac", StringComparison.OrdinalIgnoreCase));
            var sharedRigAssociation = await lookup.FindAssociationCandidatesAsync(
                new ArchiveAssociationRequest(handle.SessionId, sharedRigHead.EntryId, 128, ArchiveAssociationPurpose.Preview),
                CancellationToken.None).ConfigureAwait(false);
            Require(!sharedRigAssociation.Truncated
                && sharedRigAssociation.Candidates.Any(static entry => entry.Path == "character/model/1_pc/1_phm/phm_01.pab"),
                "head with only a shared morph-set reference lost its verifiable PAB candidate");

            var preparation = new ArchiveEntryPreparationService(sessions, native);
            var creature = Enumerable.Range(0, checked((int)handle.EntryCount)).Select(index => session.ReadEntry(index))
                .Single(static entry => entry.Path.EndsWith("/cd_m0001_00_giantent_0002.pac", StringComparison.OrdinalIgnoreCase));
            var creatureAssociation = await lookup.FindAssociationCandidatesAsync(
                new ArchiveAssociationRequest(handle.SessionId, creature.EntryId, 128, ArchiveAssociationPurpose.Preview),
                CancellationToken.None).ConfigureAwait(false);
            Require(!creatureAssociation.Truncated
                && creatureAssociation.Candidates.Any(static entry => entry.Path.EndsWith("/cd_m0001_00_giantent_nude_0002.prefabdata_xml", StringComparison.OrdinalIgnoreCase))
                && creatureAssociation.Candidates.Any(static entry => entry.Path == "character/model/1_pc/1_phm/phm_01.pab"),
                "creature body lost its nude-prefab skeleton dependency");
            foreach (var (family, stem, rig) in new[] {
                ("08_pdw", "cd_pdw_00_head_00_0005", "character/model/1_pc/2_phw/phw_01.pab"),
                ("09_pgm", "cd_pgm_00_head_00_4001", "character/model/1_pc/1_phm/phm_01.pab") })
            {
                var head = Enumerable.Range(0, checked((int)handle.EntryCount)).Select(index => session.ReadEntry(index))
                    .Single(entry => entry.Path.EndsWith($"/{stem}.pac", StringComparison.OrdinalIgnoreCase));
                var familyAssociation = await lookup.FindAssociationCandidatesAsync(
                    new ArchiveAssociationRequest(handle.SessionId, head.EntryId, 128, ArchiveAssociationPurpose.Preview),
                    CancellationToken.None).ConfigureAwait(false);
                var familyPaths = familyAssociation.Candidates.Select(static entry => entry.Path).ToHashSet();
                var bodyStem = $"cd_{family[3..]}_00_nude_00_0001";
                Require(!familyAssociation.Truncated && familyPaths.Contains(rig)
                    && familyPaths.Contains($"character/prefab/1_pc/{family}/nude/{bodyStem}.prefabdata_xml")
                    && familyPaths.Contains($"character/prefab/1_pc/{family}/head/head/{stem}.prefabdata_xml")
                    && familyAssociation.Candidates.Any(static entry => entry.Extension == ".pabc")
                    && !familyPaths.Contains("unrelated/monster.pab")
                    && !familyPaths.Contains("unrelated/body.pabc")
                    && !familyAssociation.Candidates.Any(static entry => entry.Extension == ".pac"),
                    $"{family} head lost its family-authored shared skeleton or included an unrelated body/creature");
                var familyPrepared = await preparation.PrepareManyAsync(new PrepareEntriesRequest(handle.SessionId,
                    familyAssociation.Candidates.Select(static entry => entry.EntryId).Prepend(head.EntryId).ToArray()),
                    CancellationToken.None).ConfigureAwait(false);
                Require(familyPrepared.Items.Any(item => session.ReadEntry(item.Entry.EntryId).Path == rig && File.Exists(item.PreparedPath)),
                    $"{family} shared skeleton was not delivered as prepared preview bytes");
            }
            var entryIds = association.Candidates
                .Select(static entry => entry.EntryId)
                .Prepend(selected.EntryId)
                .ToArray();
            var prepared = await preparation.PrepareManyAsync(
                new PrepareEntriesRequest(handle.SessionId, entryIds),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                prepared.Prepared == 14 && prepared.Items.Count == 14 && prepared.TotalBytes > 0,
                "preview dependency preparation batch changed");
            Require(
                prepared.Items.All(static item => File.Exists(item.PreparedPath)),
                "preview dependency preparation did not publish every bounded source");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task PreviewMaterialDependencyClosureAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateMaterialDependenciesAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("material-dependency-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var selected = Enumerable.Range(0, checked((int)handle.EntryCount))
                .Select(index => session.ReadEntry(index))
                .Single(static entry => entry.Path == "object/model/fence.pam");
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var request = new ArchiveAssociationRequest(handle.SessionId, selected.EntryId, 128, ArchiveAssociationPurpose.Preview);
            var scannedPaths = new List<string>();
            var association = await lookup.FindAssociationCandidatesAsync(request, CancellationToken.None, update =>
            {
                if (update.Phase == "preview_association_scan" && update.CurrentItem is { } path) scannedPaths.Add(path);
                return Task.CompletedTask;
            }).ConfigureAwait(false);
            var paths = association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
            Require(paths.Contains("object/texture/stone_colour.dds"), "PAM preview skipped its PAMI texture declarations");
            Require(paths.SetEquals([
                "object/model/fence.pami", "materials/shared.material", "materials/detail.app_xml",
                "object/texture/stone_colour.dds", "object/texture/stone_normal.dds", "object/texture/stone_detail.dds",
            ]) && !association.Truncated, "preview did not resolve the material dependency chain across packages");
            Require(scannedPaths.Count == 4 && scannedPaths.Distinct().Count() == 4,
                "material cycles were rescanned or DDS payloads were treated as dependency documents");
            Require(!File.Exists(Path.Combine(session.GenerationPath, "lookups.bin")),
                "material closure rebuilt the eager general lookup maps");

            using var cancellation = new CancellationTokenSource();
            var cancelled = false;
            try
            {
                await lookup.FindAssociationCandidatesAsync(request, cancellation.Token, update =>
                {
                    if (update.Phase == "preview_association_scan" && update.CurrentItem == "materials/shared.material")
                        cancellation.Cancel();
                    return Task.CompletedTask;
                }).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                cancelled = true;
            }
            Require(cancelled, "newly discovered material scans ignored cancellation");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task PreviewAnimationReferencesAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAnimationReferencesAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("animation-reference-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var lookup = new ArchiveLookupService(sessions, cache, native);
            async Task<HashSet<string>> CandidatesFor(string path)
            {
                var selected = Enumerable.Range(0, checked((int)handle.EntryCount))
                    .Select(index => session.ReadEntry(index))
                    .Single(entry => entry.Path == path);
                var association = await lookup.FindAssociationCandidatesAsync(
                    new ArchiveAssociationRequest(handle.SessionId, selected.EntryId, 128, ArchiveAssociationPurpose.Preview),
                    CancellationToken.None).ConfigureAwait(false);
                return association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
            }

            var chart = await CandidatesFor("actionchart/bin__/upperaction/basic_upper.paac").ConfigureAwait(false);
            Require(chart.Contains("actionchart/bin__/loweraction/2_mon/default_fist_lower.paac")
                && chart.Contains("actionchart/bin__/loweraction/" + new string('x', 86) + ".paac")
                && chart.Contains("sequencer/baseseq/fx/dark.paseq")
                && chart.Contains("character/motion/1_pc/1_phm/idle.paa"),
                "chart preview missed its extensionless sub-charts, sequence or root-relative clip");
            var clip = await CandidatesFor("character/motion/1_pc/1_phm/idle.paa").ConfigureAwait(false);
            Require(clip.Contains("character/motion/motion_lod__/1_pc/1_phm/idle_lod.paa")
                && !clip.Contains("character/motion/motion_lod__/1_pc/1_phm/unrelated_lod.paa"),
                "clip preview did not deliver exactly its distance LOD");
            var lod = await CandidatesFor("character/motion/motion_lod__/1_pc/1_phm/idle_lod.paa").ConfigureAwait(false);
            Require(lod.Contains("character/motion/1_pc/1_phm/idle.paa"), "LOD preview did not deliver its base clip");
            var impostor = await CandidatesFor("tree/impostor/bush_alder_01.imp").ConfigureAwait(false);
            Require(impostor.Contains("tree/impostor/bush_alder_01_impostor_color.dds")
                && impostor.Contains("tree/impostor/bush_alder_01_impostor_depth.dds")
                && !impostor.Contains("tree/impostor/bush_alder_02_impostor_color.dds"),
                "impostor preview did not deliver exactly its two atlases");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task PreviewPbdMaterialDependenciesAsync()
    {
        foreach (var (malformed, excessive) in new[] { (false, false), (true, false), (false, true) })
        {
            await using var fixture = await SyntheticArchiveFixture.CreatePbdMaterialsAsync(malformed, excessive).ConfigureAwait(false);
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(fixture.OutputRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var session = sessions.GetRequired(handle.SessionId);
            var selected = session.Index.FindEntriesByPath("character/model/dress.pac", 1).Single();
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var request = new ArchiveAssociationRequest(handle.SessionId, selected.EntryId, 128, ArchiveAssociationPurpose.Preview);
            var scanned = new List<string>();
            var association = await lookup.FindAssociationCandidatesAsync(request, CancellationToken.None, update =>
            {
                if (update.Phase == "preview_association_scan" && update.CurrentItem is { } path) scanned.Add(path);
                return Task.CompletedTask;
            }).ConfigureAwait(false);
            var paths = association.Candidates.Select(static entry => entry.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
            Require(paths.SetEquals([
                "character/modelproperty/dress.pac_xml", "character/descriptors/pbd/pbdconfig.xml",
                "character/descriptors/pbd/Material/Armor/Lower_Physics.xml",
                "character/descriptors/pbd/support/shared.xml", "character/descriptors/pbd/Material/Extra.xml",
            ]), "symbolic PBD references did not resolve exactly through the catalogue across packages");
            Require(association.Truncated == (malformed || excessive), "malformed or oversized PBD references were reported as complete");
            Require(scanned.Count == 6 && scanned.Distinct().Count() == 6,
                "PBD catalogue was scanned repeatedly or unrelated profiles were traversed");
            Require(!File.Exists(Path.Combine(session.GenerationPath, "lookups.bin")), "PBD lookup rebuilt general lookup maps");
            var preparation = new ArchiveEntryPreparationService(sessions, native);
            var prepared = await preparation.PrepareManyAsync(new PrepareEntriesRequest(
                handle.SessionId, association.Candidates.Select(static entry => entry.EntryId).ToArray()), CancellationToken.None).ConfigureAwait(false);
            var profile = prepared.Items.Single(item => item.Entry.DisplayPath.EndsWith("/Lower_Physics.xml", StringComparison.Ordinal));
            Require(prepared.Prepared == 5 && (await File.ReadAllTextAsync(profile.PreparedPath)).Contains("<Gravity>-3.5</Gravity>"),
                "resolved PBD profile did not reach the prepared source snapshot");
            if (malformed || excessive) continue;
            using var cancellation = new CancellationTokenSource();
            var cancelled = false;
            try
            {
                await lookup.FindAssociationCandidatesAsync(request, cancellation.Token, update =>
                {
                    if (update.CurrentItem == "character/descriptors/pbd/pbdconfig.xml") cancellation.Cancel();
                    return Task.CompletedTask;
                }).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (cancellation.IsCancellationRequested) { cancelled = true; }
            Require(cancelled, "PBD catalogue discovery ignored cancellation");
        }
    }

    private static async Task PreviewMaterialDependencyBoundsAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateMaterialChainAsync(514).ConfigureAwait(false);
        var cacheRoot = TempDirectory("material-dependency-bounds");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var selected = sessions.GetRequired(handle.SessionId).Index.FindEntriesByPath("materials/link0000.material", 1).Single();
            var lookup = new ArchiveLookupService(sessions, cache, native);
            var scans = 0;
            var association = await lookup.FindAssociationCandidatesAsync(
                new ArchiveAssociationRequest(handle.SessionId, selected.EntryId, 4096, ArchiveAssociationPurpose.Preview),
                CancellationToken.None,
                update =>
                {
                    if (update.Phase == "preview_association_scan") scans++;
                    return Task.CompletedTask;
                }).ConfigureAwait(false);
            Require(scans == 512 && association.Truncated, "material reference closure exceeded its scan bound or claimed completeness");
            Require(!association.Candidates.Any(static entry => entry.Path == "texture/final.dds"),
                "material dependency traversal crossed its reported scan bound");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task DuplicateOverrideStateAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateDuplicateOverridesAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("override-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var session = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var queries = new ArchiveQueryService(sessions);
            var all = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId),
                generation: 1,
                CancellationToken.None).ConfigureAwait(false);
            var rows = queries.FetchPage(session.SessionId, new FetchPageRequest(all.QueryId, PageSize: 8)).Rows;
            Require(rows.Count == 2, "duplicate fixture count changed");
            var original = rows.Single(static row => row.SourcePamt.Contains("0009", StringComparison.OrdinalIgnoreCase));
            var mod = rows.Single(static row => row.SourcePamt.Contains("dmm1", StringComparison.OrdinalIgnoreCase));
            Require(!original.IsActiveOverride && original.OverrideState == "Shadowed original", "original override state changed");
            Require(mod.IsActiveOverride && mod.OverrideState == "Active mod", "mod override state changed");

            var active = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId, ActiveOverridesOnly: true),
                generation: 2,
                CancellationToken.None).ConfigureAwait(false);
            var activeRows = queries.FetchPage(session.SessionId, new FetchPageRequest(active.QueryId)).Rows;
            Require(activeRows is [{ OverrideState: "Active mod" }], "active-override filter changed");

            var lookup = new ArchiveLookupService(sessions, cache, native);
            var exports = new ArchiveExportService(sessions, queries, lookup, native);
            var overwriteRoot = Path.Combine(fixture.OutputRoot, "duplicate-overwrite");
            var overwritten = await exports.ExportAsync(
                new ArchiveExportRequest(
                    session.SessionId,
                    ArchiveExportSelectionKind.Query,
                    overwriteRoot,
                    QueryId: all.QueryId,
                    CollisionPolicy: ArchiveExportCollisionPolicy.Overwrite),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                overwritten.Requested == 2 && overwritten.Exported == 1 &&
                await File.ReadAllBytesAsync(Path.Combine(overwriteRoot, "character", "model", "duplicate.pac"))
                    .ConfigureAwait(false) is [0x02],
                "duplicate overwrite export did not preserve the active mod bytes");

            var renameRoot = Path.Combine(fixture.OutputRoot, "duplicate-rename");
            var renamed = await exports.ExportAsync(
                new ArchiveExportRequest(
                    session.SessionId,
                    ArchiveExportSelectionKind.Query,
                    renameRoot,
                    QueryId: all.QueryId,
                    CollisionPolicy: ArchiveExportCollisionPolicy.Rename),
                CancellationToken.None).ConfigureAwait(false);
            Require(
                renamed.Exported == 2 &&
                renamed.Items.Count(static item => item.Status == "renamed") == 1 &&
                await File.ReadAllBytesAsync(Path.Combine(renameRoot, "character", "model", "duplicate.pac"))
                    .ConfigureAwait(false) is [0x01] &&
                await File.ReadAllBytesAsync(Path.Combine(renameRoot, "character", "model", "duplicate_2.pac"))
                    .ConfigureAwait(false) is [0x02],
                "duplicate rename export did not preserve both ordered payloads");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    // Text Search's Python search must agree with these rules; see cdmw/core/text_search.py.
    private static Task TextSearchMatchingRulesAsync()
    {
        static bool Filter(string path, string filter) => ArchiveTextSearchService.PathMatchesFilter(path, filter);
        Require(Filter("ui/Sub/Panel.XML", "sub/"), "plain path filter stopped matching case-insensitively");
        Require(!Filter("ui/panel.xml", "*.json"), "file-name wildcard matched another extension");
        Require(Filter("ui/sub/panel.xml", "*.xml"), "file-name wildcard missed a nested file");
        Require(!Filter("ui/a.xml/panel.txt", "*.xml"), "file-name wildcard matched a folder name");
        Require(!Filter("a/b/c.xml", "a*.xml"), "file-name wildcard crossed folders");
        Require(Filter("character/object/x.xml", "object/*"), "folder wildcard missed a nested folder");
        Require(Filter("ui/sub/panel.xml", "ui/*.xml"), "folder wildcard did not cross folders");
        Require(!Filter("game/ui/panel.xml", "/ui/*"), "root-anchored wildcard matched a nested folder");
        Require(Filter(@"ui\panel_01.xml", "panel_??.xml"), "single-character wildcard or backslash path changed");

        // Line numbers count LF only, which is how the search reports them after normalising.
        static int[] Lines(string text, string query)
        {
            var normalized = ArchiveTextSearchService.NormalizeLineEndings(text);
            return ArchiveTextSearchService.FindTextMatches(text, query, useRegularExpression: true, caseSensitive: false)
                .Select(match => normalized[..match.Index].Count(static c => c == '\n') + 1)
                .ToArray();
        }
        var crlf = "<Material a/>\r\nfoo\r\n<material b/>\r\n";
        Require(Lines(crlf, "^<material").SequenceEqual(new[] { 1, 3 }), "^ stopped matching at every line start");
        Require(Lines(crlf, "/>$").SequenceEqual(new[] { 1, 3 }), "$ missed CRLF line ends");
        Require(!ArchiveTextSearchService.FindTextMatches(crlf, "^", true, false).Any(), "empty regex matches were reported");
        return Task.CompletedTask;
    }

    private static async Task QuerySortParityAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateSortParityAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("sort-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var session = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var queries = new ArchiveQueryService(sessions);

            var naturalNames = await queries.CreateAsync(
                new ArchiveQuery(
                    session.SessionId,
                    Extensions: [".bin"],
                    SortField: ArchiveSortField.Name,
                    SortActive: true),
                generation: 1,
                CancellationToken.None).ConfigureAwait(false);
            var naturalRows = queries.FetchPage(
                session.SessionId,
                new FetchPageRequest(naturalNames.QueryId, PageSize: 16)).Rows;
            Require(
                naturalRows.Select(static row => row.Name).SequenceEqual(["item2.bin", "item10.bin"]),
                "natural numeric name ordering changed");

            var roleAscending = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId, SortField: ArchiveSortField.Role, SortActive: true),
                generation: 2,
                CancellationToken.None).ConfigureAwait(false);
            var ascendingPaths = queries.FetchPage(
                session.SessionId,
                new FetchPageRequest(roleAscending.QueryId, PageSize: 16)).Rows.Select(static row => row.Path);
            Require(
                ascendingPaths.SequenceEqual(
                    [
                        "roles/sidecar.pac_xml",
                        "roles/model.pac",
                        "roles/property.pamhc",
                        "names/item2.bin",
                        "names/item10.bin",
                    ]),
                "legacy role-display ordering changed");

            var roleDescending = await queries.CreateAsync(
                new ArchiveQuery(
                    session.SessionId,
                    SortField: ArchiveSortField.Role,
                    SortActive: true,
                    SortDescending: true),
                generation: 3,
                CancellationToken.None).ConfigureAwait(false);
            var descendingPaths = queries.FetchPage(
                session.SessionId,
                new FetchPageRequest(roleDescending.QueryId, PageSize: 16)).Rows.Select(static row => row.Path);
            Require(
                descendingPaths.SequenceEqual(
                    [
                        "names/item10.bin",
                        "names/item2.bin",
                        "roles/property.pamhc",
                        "roles/model.pac",
                        "roles/sidecar.pac_xml",
                    ]),
                "descending role-display ordering changed");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    /// <summary>
    /// Folder children come from a prefix range over the sorted index rather than a
    /// pass over every entry, so the boundaries have to hold exactly: a folder must
    /// not absorb a sibling that merely shares its opening characters, and the order
    /// has to be the index's own, which puts '_' before a letter.
    /// </summary>
    private static async Task FolderChildrenPrefixWalkAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateFolderHierarchyAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("folders-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var session = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var queries = new ArchiveQueryService(sessions);
            var query = await queries.CreateAsync(
                new ArchiveQuery(session.SessionId, ViewMode: ArchiveViewMode.Folders),
                generation: 1,
                CancellationToken.None).ConfigureAwait(false);

            ArchiveChildrenResult Children(string? parent, int limit = 64, int offset = 0) =>
                queries.FetchChildren(
                    session.SessionId,
                    new ArchiveChildrenRequest(query.QueryId, parent, null, limit, offset));

            var root = Children(null);
            Require(
                root.Children.Select(static child => (child.Key, child.IsFolder, child.MatchCount)).SequenceEqual(
                    [("other", true, 1L), ("tree", true, 11L)]),
                "root folder listing changed");

            var tree = Children("tree");
            Require(tree.TotalChildren == 10, $"tree child count is {tree.TotalChildren}, expected 10");
            Require(
                tree.Children.Where(static child => child.IsFolder)
                    .Select(static child => (child.Key, child.Label, child.MatchCount))
                    .SequenceEqual([("tree/a_b", "a_b", 2L), ("tree/ab", "ab", 1L), ("tree/zz", "zz", 1L)]),
                "subfolder grouping or index ordering changed");
            Require(
                tree.Children.Where(static child => !child.IsFolder)
                    .Select(static child => child.Entry!.Path)
                    .SequenceEqual(
                        [
                            "tree/a.pac",
                            "tree/a_b.pac",
                            "tree/file01.bin",
                            "tree/file02.bin",
                            "tree/file03.bin",
                            "tree/file04.bin",
                            "tree/file05.bin",
                        ]),
                "direct file listing changed");

            // 'tree/a' is not a folder: neither 'tree/a_b' nor 'tree/ab' may answer for it.
            var partialSegment = Children("tree/a");
            Require(partialSegment.TotalChildren == 0, "a partial path segment matched a folder");
            var underscoreFolder = Children("tree/a_b");
            Require(
                underscoreFolder.Children.Select(static child => child.Entry!.Path).SequenceEqual(
                    ["tree/a_b/one.pac", "tree/a_b/two.pac"]),
                "underscore folder listing changed");
            var nested = Children("tree/zz");
            Require(
                nested.Children is [{ Key: "tree/zz/deep", IsFolder: true, MatchCount: 1 }],
                "nested folder listing changed");

            var firstPage = Children("tree", limit: 4);
            var secondPage = Children("tree", limit: 4, offset: 4);
            var thirdPage = Children("tree", limit: 4, offset: 8);
            Require(
                firstPage.NextOffset == 4 && secondPage.NextOffset == 8 && thirdPage.NextOffset is null,
                "folder paging continuation changed");
            Require(
                firstPage.Children.Concat(secondPage.Children).Concat(thirdPage.Children)
                    .Select(static child => child.Key)
                    .SequenceEqual(tree.Children.Select(static child => child.Key)),
                "paged folder children do not reassemble the whole listing");

            // A sorted query cannot use the prefix walk; the scan fallback must still answer.
            var sorted = await queries.CreateAsync(
                new ArchiveQuery(
                    session.SessionId,
                    ViewMode: ArchiveViewMode.Folders,
                    SortField: ArchiveSortField.OriginalSize,
                    SortActive: true),
                generation: 2,
                CancellationToken.None).ConfigureAwait(false);
            var scanned = queries.FetchChildren(
                session.SessionId,
                new ArchiveChildrenRequest(sorted.QueryId, "tree", null, 64));
            Require(scanned.TotalChildren == 10, $"scan fallback child count is {scanned.TotalChildren}, expected 10");
            Require(
                scanned.Children.Where(static child => child.IsFolder)
                    .Select(static child => child.MatchCount)
                    .Order()
                    .SequenceEqual([1L, 1L, 2L]),
                "scan fallback subfolder counts changed");

            var categoryFiltered = queries.FetchChildren(
                session.SessionId,
                new ArchiveChildrenRequest(query.QueryId, "tree", "Model", 64));
            Require(
                categoryFiltered.Children.Where(static child => !child.IsFolder)
                    .Select(static child => child.Entry!.Path)
                    .SequenceEqual(["tree/a.pac", "tree/a_b.pac"]),
                "role-filtered folder children changed");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    /// <summary>
    /// Every stored path has to be findable by exact path. The index is ordered by an
    /// ASCII-lowercase fold, so a search that folds to upper case reads '_'-adjacent
    /// neighbours as descending, converges on the wrong position, and reports a path
    /// that is present as missing — silently, because the callers fall through to a
    /// basename guess or to nothing at all.
    /// </summary>
    private static async Task ExactPathLookupFollowsIndexOrderAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateUnderscoreOrderingAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("underscore-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var index = sessions.GetRequired(handle.SessionId).Index;

            var missing = SyntheticArchiveFixture.UnderscoreOrderingPaths
                .Where(path => index.FindEntriesByPath(path, 4).Count == 0)
                .ToArray();
            Require(
                missing.Length == 0,
                $"{missing.Length} stored paths did not resolve by exact path, first: {missing.FirstOrDefault()}");

            // The result is the entry that was asked for, not a neighbour.
            foreach (var path in SyntheticArchiveFixture.UnderscoreOrderingPaths)
            {
                var matches = index.FindEntriesByPath(path, 4);
                Require(
                    matches.All(match => match.Path.Equals(path, StringComparison.OrdinalIgnoreCase)),
                    $"exact-path lookup for {path} returned a different entry");
            }

            Require(index.FindEntriesByPath("motion/facial/absent_00.paa", 4).Count == 0, "an absent path resolved");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task CompactDlcItemsAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateCurrentItemNamesAsync(compactDlc: true).ConfigureAwait(false);
        var cacheRoot = TempDirectory("compact-dlc-cache");
        try
        {
            var native = new NativeArchiveCore();
            using var sessions = new ArchiveSessionManager(native, new ArchiveCacheStore(cacheRoot));
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var builder = new ArchiveItemCatalogBuildService(sessions, native);
            var built = await builder.BuildAsync(new BuildNameIndexRequest(handle.SessionId), null, CancellationToken.None).ConfigureAwait(false);
            Require(built.Available && built.ItemCount == 4, "compact base/DLC table rows were lost");
            var service = new ArchiveItemCatalogService(sessions, builder);
            var result = await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, "4001"), null, CancellationToken.None).ConfigureAwait(false);
            Require(result.Items.Count == 1 && result.Items[0].DisplayName == "DLC Helmet", "DLC table/localization join failed");
            Require(result.Items[0].PacFiles.SequenceEqual(new[] { "cd_shared_armor_0002.pac" }), "compact StringInfo prefab join failed");
            var original = await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, "1234"), null, CancellationToken.None).ConfigureAwait(false);
            Require(original.Items.Count == 1 && original.Items[0].DisplayName == "Current Blade", "DLC erased base item names");
            Require(original.Items[0].InternalName == "Updated_Sword", "DLC override fixture was not applied");
            var dlcOnly = await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, OnlyDlc: true), null, CancellationToken.None);
            Require(dlcOnly.TotalMatches == 1 && dlcOnly.Items[0].ItemId == 4001
                && dlcOnly.Categories.Sum(static facet => facet.DlcCount) == 1,
                "DLC-only included a base override or lost the new item/facet count");
            Require((await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, "1234", OnlyDlc: true), null, CancellationToken.None)).TotalMatches == 0,
                "DLC-only query returned an updated base item");
            var scopes = new ArchiveItemCatalogScopeService(sessions, builder, new ArchiveLookupService(sessions, new ArchiveCacheStore(cacheRoot), native));
            Require((await scopes.ResolveAsync(new ItemCatalogScopeRequest(handle.SessionId, OnlyDlc: true), null, CancellationToken.None)).ItemCount == 1,
                "DLC-only scope ignored its filter");
            Require((await scopes.ResolveAsync(new ItemCatalogScopeRequest(handle.SessionId, ItemIds: [1234, 4001], OnlyDlc: true), null, CancellationToken.None)).ItemCount == 1,
                "DLC-only explicit scope included a base override");
            using (var reopenedSessions = new ArchiveSessionManager(native, new ArchiveCacheStore(cacheRoot)))
            {
                var reopened = await reopenedSessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None);
                var reopenedBuilder = new ArchiveItemCatalogBuildService(reopenedSessions, native);
                Require((await reopenedBuilder.BuildAsync(new BuildNameIndexRequest(reopened.SessionId), null, CancellationToken.None)).UsedCache,
                    "DLC cache was not reused");
                var cachedDlc = await new ArchiveItemCatalogService(reopenedSessions, reopenedBuilder).SearchAsync(
                    new ItemCatalogSearchRequest(reopened.SessionId, OnlyDlc: true), null, CancellationToken.None);
                Require(cachedDlc.TotalMatches == 1 && cachedDlc.Items[0].ItemId == 4001, "DLC origin was lost in the cache");
            }
            var signature = ArchiveItemSources.MountSignature(fixture.Root);
            var mountPath = Path.Combine(fixture.Root, "dlc", "dlc_01", "meta", "0.papgt");
            var mountBytes = await File.ReadAllBytesAsync(mountPath).ConfigureAwait(false);
            mountBytes[^1] ^= 1;
            await File.WriteAllBytesAsync(mountPath, mountBytes).ConfigureAwait(false);
            Require(signature != ArchiveItemSources.MountSignature(fixture.Root), "DLC mount edits did not invalidate the catalogue signature");
            var empty = Path.Combine(fixture.Root, "empty");
            Directory.CreateDirectory(Path.Combine(empty, "meta"));
            await File.WriteAllBytesAsync(Path.Combine(empty, "meta", "0.papgt"),
                new byte[] { 0x81, 0x16, 0, 2 }.Concat(new byte[68]).ToArray()).ConfigureAwait(false);
            var entry = sessions.GetRequired(handle.SessionId).Index.FindEntriesByPath("character/model/cd_shared_armor_0002.pac").First();
            Require(!new ArchiveItemSources(empty).Accepts(entry), "an empty mount table accepted unmounted files");
        }
        finally { DeleteDirectory(cacheRoot); }
    }

    private static async Task CurrentItemNamesAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateCurrentItemNamesAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("current-names-cache");
        try
        {
            var native = new NativeArchiveCore();
            using var sessions = new ArchiveSessionManager(native, new ArchiveCacheStore(cacheRoot));
            var handle = await sessions.OpenAsync(new OpenArchiveRequest(fixture.Root), CancellationToken.None).ConfigureAwait(false);
            var builder = new ArchiveItemCatalogBuildService(sessions, native);
            var built = await builder.BuildAsync(new BuildNameIndexRequest(handle.SessionId), null, CancellationToken.None).ConfigureAwait(false);
            Require(built.Available && built.ItemCount == 3, "current row directory lost an item without models");
            var service = new ArchiveItemCatalogService(sessions, builder);
            var translated = await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, "سيف الاختبار"), null, CancellationToken.None).ConfigureAwait(false);
            Require(translated.Items.Count == 1 && translated.Items[0].DisplayName == "Current Blade",
                "mount order or split localization was ignored");
            Require(translated.Items[0].PacFiles.SequenceEqual(new[] { "cd_shared_armor_0002.pac" }),
                "Item Finder exposed a guessed PAC filename that does not exist in the archives");
            var missing = await service.SearchAsync(new ItemCatalogSearchRequest(handle.SessionId, "1236"), null, CancellationToken.None).ConfigureAwait(false);
            Require(missing.Items.Count == 1 && missing.Items[0].DisplayName == "Light Saber Two Hand Sword"
                && missing.Items[0].Evidence.Contains("generated friendly name"), "missing localization was not identified");
            var session = sessions.GetRequired(handle.SessionId);
            var model = session.Index.FindEntriesByPath("character/model/cd_shared_armor_0002.pac").Single();
            var names = session.ReadEntry(model.EntryId).ExactName.Split(" / ");
            Require(names.Contains("Current Blade") && names.Contains("Blade") && names.Length == 2,
                "the current prefab join lost a distinct shared name or used an obsolete overlay");
            var again = await builder.BuildAsync(new BuildNameIndexRequest(handle.SessionId), null, CancellationToken.None).ConfigureAwait(false);
            Require(again.UsedCache && again.ItemCount == 3, "current item catalogue was not reusable");
        }
        finally { DeleteDirectory(cacheRoot); }
    }

    private static async Task ArchiveNameIndexAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateNameIndexAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("names-cache");
        try
        {
            var native = new NativeArchiveCore();
            var cache = new ArchiveCacheStore(cacheRoot);
            using var sessions = new ArchiveSessionManager(native, cache);
            var handle = await sessions.OpenAsync(
                new OpenArchiveRequest(fixture.Root),
                CancellationToken.None).ConfigureAwait(false);
            var service = new ArchiveNameIndexService(sessions, cache, native);
            // A cold archive reports neither, which is what lets a preview lookup skip
            // the multi-second build instead of blocking the first click on it.
            Require(
                !service.IsWarm(handle.SessionId) && !service.IsPublished(handle.SessionId),
                "a cold archive reported a name index that has not been built");
            var index = await service.WarmAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
            Require(index.IsAvailable && index.HasNames, $"synthetic archive name index is unavailable: {index.UnavailableReason}");
            Require(
                index.ExactNames.TryGetValue("cd_test_01_sword", out var exactName) && exactName == "Synthetic Blade",
                "exact prefab-hash localization mapping changed");
            Require(
                index.RelatedNames.TryGetValue("cd_marni_laser_hel_0001", out var relatedName) && relatedName == "Synthetic Blade",
                "StringInfo related-name mapping changed");

            var session = sessions.GetRequired(handle.SessionId);
            var exactEntry = session.Index.FindEntriesByPath("character/model/cd_test_01_sword.pac").Single();
            var enrichedExact = session.ReadEntry(exactEntry.EntryId);
            Require(
                enrichedExact.KnownName == "Synthetic Blade" &&
                enrichedExact.ExactName == "Synthetic Blade" &&
                enrichedExact.ItemName == "Synthetic Blade" &&
                enrichedExact.NameEvidence == "Exact localization",
                "exact archive name evidence changed");
            var relatedEntry = session.Index.FindEntriesByPath("character/model/cd_marni_laser_hel_0001_index01.pac").Single();
            var enrichedRelated = session.ReadEntry(relatedEntry.EntryId);
            Require(
                enrichedRelated.KnownName.Length == 0 &&
                enrichedRelated.ItemName == "Synthetic Blade" &&
                enrichedRelated.NameEvidence == "Synthetic Blade",
                "related archive name evidence changed");
            var prefabDependencyEntry = session.Index.FindEntriesByPath("character/model/cd_shared_armor_0002.pac").Single();
            var enrichedPrefabDependency = session.ReadEntry(prefabDependencyEntry.EntryId);
            Require(
                enrichedPrefabDependency.KnownName == "Synthetic Blade" &&
                enrichedPrefabDependency.ExactName == "Synthetic Blade",
                "a model reached through the item's prefab did not inherit the item name");
            var iconEntry = session.Index.FindEntriesByPath("ui/itemicon/itemicon_prefab_cd_marni_laser_hel_0001_n.dds").Single();
            var enrichedIcon = session.ReadEntry(iconEntry.EntryId);
            Require(
                enrichedIcon.ExactName.Length == 0 && enrichedIcon.NameEvidence == "Synthetic Blade",
                "derived item-icon texture name evidence changed");

            var persistedPath = Path.Combine(session.GenerationPath, "names.bin");
            Require(File.Exists(persistedPath), "available archive name index was not persisted");
            Require(
                service.IsWarm(handle.SessionId) && service.IsPublished(handle.SessionId),
                "a built name index did not report itself warm and published");
            var reloadedService = new ArchiveNameIndexService(sessions, cache, native);
            var reloaded = await reloadedService.WarmAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
            Require(
                reloaded.IsAvailable && reloaded.ExactNames.SequenceEqual(index.ExactNames),
                "persisted archive name index did not round-trip");

            var itemBuilder = new ArchiveItemCatalogBuildService(sessions, native);
            var itemBuild = await itemBuilder.BuildAsync(
                new BuildNameIndexRequest(handle.SessionId),
                null,
                CancellationToken.None).ConfigureAwait(false);
            var itemService = new ArchiveItemCatalogService(sessions, itemBuilder);
            var itemSearch = await itemService.SearchAsync(
                new ItemCatalogSearchRequest(handle.SessionId, "Synthetic Blade"),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(
                itemBuild.Available
                && itemSearch.Items.Count == 1
                && itemSearch.Items[0].ModelStems.Contains("cd_shared_armor_0002", StringComparer.OrdinalIgnoreCase)
                && itemSearch.Items[0].PacFiles.Contains("cd_shared_armor_0002.pac", StringComparer.OrdinalIgnoreCase),
                "the item catalogue did not publish its prefab-resolved model dependency");
            var syntheticItem = itemSearch.Items[0];
            var itemScope = new ArchiveItemCatalogScopeService(
                sessions,
                itemBuilder,
                new ArchiveLookupService(sessions, cache, native));
            var scoped = await itemScope.ResolveAsync(
                new ItemCatalogScopeRequest(
                    handle.SessionId,
                    ItemIds: [syntheticItem.ItemId],
                    IncludeRelated: false),
                null,
                CancellationToken.None).ConfigureAwait(false);
            Require(
                scoped.EntryIds.Contains(prefabDependencyEntry.EntryId),
                "the Item Finder scope omitted the prefab-resolved model dependency");
            var itemCatalogueDependency = session.ReadEntry(prefabDependencyEntry.EntryId);
            Require(
                itemCatalogueDependency.KnownName == "Synthetic Blade",
                "the item catalogue name index dropped the prefab-resolved model name");

            // A late stand-alone warm-up (a `name:` query, a preview's background
            // build) must keep serving the catalogue's richer index, not swap in
            // names.bin's smaller map.
            Require(session.TryGetNameIndex(out var catalogueIndex) && catalogueIndex is not null,
                "the item catalogue did not publish a name index");
            var lateWarm = await new ArchiveNameIndexService(sessions, cache, native)
                .WarmAsync(handle.SessionId, CancellationToken.None).ConfigureAwait(false);
            Require(
                ReferenceEquals(lateWarm, catalogueIndex)
                    && session.TryGetNameIndex(out var afterLateWarm)
                    && ReferenceEquals(afterLateWarm, catalogueIndex),
                "a late stand-alone name warm-up replaced the item catalogue's name index");
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static async Task BoundedProtocolReaderAsync()
    {
        var oversized = new byte[WorkerProtocol.MaximumMessageBytes + 2];
        Array.Fill(oversized, (byte)'x');
        oversized[^1] = (byte)'\n';
        var valid = Encoding.UTF8.GetBytes("{}\n");
        await using var stream = new MemoryStream(oversized.Concat(valid).ToArray());
        var reader = new BoundedLineReader(stream, WorkerProtocol.MaximumMessageBytes);
        await ExpectAsync<InvalidDataException>(() => reader.ReadLineAsync(CancellationToken.None)).ConfigureAwait(false);
        Require(await reader.ReadLineAsync(CancellationToken.None).ConfigureAwait(false) == "{}", "bounded reader did not recover at the next message");
    }

    private static async Task SourceIndependenceAndBaselineAsync()
    {
        var root = RepositoryRoot();
        var backendRoot = Path.Combine(root, "tools", "dotnet_archive_backend");
        var sourceFiles = Directory.EnumerateFiles(backendRoot, "*", SearchOption.AllDirectories)
            .Where(static path => path.EndsWith(".cs", StringComparison.OrdinalIgnoreCase) ||
                path.EndsWith(".csproj", StringComparison.OrdinalIgnoreCase) ||
                path.EndsWith(".slnx", StringComparison.OrdinalIgnoreCase))
            .Where(static path => !path.Contains($"{Path.DirectorySeparatorChar}bin{Path.DirectorySeparatorChar}", StringComparison.OrdinalIgnoreCase) &&
                !path.Contains($"{Path.DirectorySeparatorChar}obj{Path.DirectorySeparatorChar}", StringComparison.OrdinalIgnoreCase))
            .ToArray();
        var liteNamespace = "Cdmw." + "ArchiveLite";
        var liteBinary = "cdmw-" + "archive-core";
        var liteAbi = "cdmw_" + "archive_";
        foreach (var path in sourceFiles)
        {
            var text = await File.ReadAllTextAsync(path).ConfigureAwait(false);
            Require(!text.Contains(liteNamespace, StringComparison.Ordinal), $"Archive Lite namespace leaked into {path}");
            Require(!text.Contains(liteBinary, StringComparison.Ordinal), $"Archive Lite native binary leaked into {path}");
            var withoutSharedAccelerator = text.Replace("cdmw_archive_accelerator", string.Empty, StringComparison.Ordinal);
            Require(!withoutSharedAccelerator.Contains(liteAbi, StringComparison.Ordinal), $"Archive Lite native ABI leaked into {path}");
        }

        var baselinePath = Path.Combine(backendRoot, "baselines", "synthetic-v2.json");
        using var baseline = JsonDocument.Parse(await File.ReadAllTextAsync(baselinePath).ConfigureAwait(false));
        var rootElement = baseline.RootElement;
        Require(rootElement.GetProperty("entry_count").GetInt32() == 4, "synthetic baseline entry count changed");
        var paths = rootElement.GetProperty("identities").EnumerateArray()
            .Select(static row => row.GetProperty("path").GetString())
            .ToArray();
        Require(
            paths.SequenceEqual(["binary/blob.bin", "materials/sample.material", "text/hello.txt", "texture/test.dds"]),
            "synthetic baseline path order changed");
    }

    private static async Task StdioWorkerPingShutdownAsync()
    {
        await using var fixture = await SyntheticArchiveFixture.CreateAsync().ConfigureAwait(false);
        var cacheRoot = TempDirectory("worker-cache");
        try
        {
            var executable = WorkerExecutable();
            Require(File.Exists(executable), $"worker executable is missing: {executable}");
            using var process = new Process
            {
                StartInfo = new ProcessStartInfo
                {
                    FileName = executable,
                    UseShellExecute = false,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                },
                EnableRaisingEvents = true,
            };
            process.StartInfo.ArgumentList.Add("--cache-root");
            process.StartInfo.ArgumentList.Add(cacheRoot);
            Require(process.Start(), "worker process did not start");
            try
            {
                var ping = WorkerProtocol.Request(
                    Guid.NewGuid(),
                    11,
                    WorkerProtocol.Ping,
                    new PingRequest("tests"));
                await SendAsync(process, ping).ConfigureAwait(false);
                var started = await ReadMessageAsync(process).ConfigureAwait(false);
                var result = await ReadMessageAsync(process).ConfigureAwait(false);
                Require(started.Status == WorkerMessageStatus.Started, "worker did not acknowledge ping");
                Require(result.Status == WorkerMessageStatus.Result, "worker ping did not complete");
                var pingResult = WorkerProtocol.ReadPayload<PingResult>(result);
                Require(pingResult is { ProtocolVersion: 3, NativeAbiVersion: 1, IndexVersion: 3 }, "worker ping compatibility data changed");
                Require(pingResult?.Capabilities?.Contains("archive_ignored_folders_v1") == true,
                    "worker did not advertise custom folder exclusions");
                Require(pingResult?.Capabilities?.Contains("archive_ignored_folders_v2") == true,
                    "worker did not advertise removable default exclusions");
                Require(pingResult?.Capabilities?.Contains("text_search_bytes_v1") == true,
                    "worker did not advertise byte search");

                var ignoredFolder = Path.Combine(fixture.Root, "My backups");
                Directory.CreateDirectory(ignoredFolder);
                await File.WriteAllTextAsync(Path.Combine(ignoredFolder, "0.pamt"), "unreadable backup archive").ConfigureAwait(false);

                var openId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    openId,
                    20,
                    WorkerProtocol.OpenArchive,
                    new OpenArchiveRequest(fixture.Root, IgnoredFolders: ["my BACKUPS"]))).ConfigureAwait(false);
                var openResult = await ReadTerminalAsync(process, openId).ConfigureAwait(false);
                Require(openResult.Status == WorkerMessageStatus.Result, "worker archive open failed");
                var session = WorkerProtocol.ReadPayload<ArchiveSessionHandle>(openResult)
                    ?? throw new InvalidDataException("worker open result has no session handle");
                Require(session.EntryCount == 4 && openResult.SessionId == session.SessionId, "worker open session envelope changed");

                var queryId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    queryId,
                    21,
                    WorkerProtocol.CreateQuery,
                    new CreateQueryRequest(new ArchiveQuery(session.SessionId, Extensions: [".txt"])),
                    session.SessionId)).ConfigureAwait(false);
                var queryResult = await ReadTerminalAsync(process, queryId).ConfigureAwait(false);
                var query = WorkerProtocol.ReadPayload<ArchiveQueryHandle>(queryResult)
                    ?? throw new InvalidDataException("worker query result is empty");
                Require(query.TotalMatches == 1 && query.Generation == 21, "worker query generation or count changed");

                var pageId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    pageId,
                    21,
                    WorkerProtocol.FetchPage,
                    new FetchPageRequest(query.QueryId),
                    session.SessionId)).ConfigureAwait(false);
                var pageResult = await ReadTerminalAsync(process, pageId).ConfigureAwait(false);
                var page = WorkerProtocol.ReadPayload<ArchivePage>(pageResult)
                    ?? throw new InvalidDataException("worker page result is empty");
                Require(page.Rows.Count == 1 && page.Rows[0].Path == "text/hello.txt", "worker page result changed");

                var defaultDirectory = Path.Combine(fixture.Root, "dmmsa");
                Directory.CreateDirectory(defaultDirectory);
                File.Copy(fixture.Pamt, Path.Combine(defaultDirectory, "0.pamt"));
                File.Copy(fixture.Paz, Path.Combine(defaultDirectory, "0.paz"));
                var editableOpenId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    editableOpenId, 22, WorkerProtocol.OpenArchive,
                    new OpenArchiveRequest(fixture.Root, IgnoredFolders: ["my BACKUPS"], UseDefaultIgnoredFolders: false))).ConfigureAwait(false);
                var editableResult = await ReadTerminalAsync(process, editableOpenId).ConfigureAwait(false);
                Require(editableResult.Status == WorkerMessageStatus.Result
                    && WorkerProtocol.ReadPayload<ArchiveSessionHandle>(editableResult)?.EntryCount == 8,
                    "worker did not include a default folder removed from the editable list");
                var editableHealthId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    editableHealthId, 22, WorkerProtocol.CacheHealth,
                    new CacheHealthRequest(fixture.Root, IgnoredFolders: ["my BACKUPS"], UseDefaultIgnoredFolders: false))).ConfigureAwait(false);
                var editableHealth = await ReadTerminalAsync(process, editableHealthId).ConfigureAwait(false);
                Require(editableHealth.Status == WorkerMessageStatus.Result
                    && WorkerProtocol.ReadPayload<CacheHealthResult>(editableHealth)?.State == "current",
                    "worker cache health reapplied removed defaults");

                var unavailableNameQueryId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    unavailableNameQueryId,
                    22,
                    WorkerProtocol.CreateQuery,
                    new CreateQueryRequest(new ArchiveQuery(session.SessionId, IncludeText: "name:Crimson")),
                    session.SessionId)).ConfigureAwait(false);
                var unavailableNameQuery = await ReadTerminalAsync(process, unavailableNameQueryId).ConfigureAwait(false);
                Require(
                    unavailableNameQuery.Status == WorkerMessageStatus.Error &&
                    unavailableNameQuery.Error?.Message.Contains("iteminfo.pabgb", StringComparison.OrdinalIgnoreCase) == true,
                    "explicit name query silently degraded without archive name sources");

                var concurrentA = Guid.NewGuid();
                var concurrentB = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    concurrentA,
                    30,
                    WorkerProtocol.Ping,
                    new PingRequest("concurrent-a"))).ConfigureAwait(false);
                await SendAsync(process, WorkerProtocol.Request(
                    concurrentB,
                    31,
                    WorkerProtocol.Ping,
                    new PingRequest("concurrent-b"))).ConfigureAwait(false);
                var concurrentResults = new Dictionary<Guid, WorkerMessage>();
                while (concurrentResults.Count < 2)
                {
                    var message = await ReadMessageAsync(process).ConfigureAwait(false);
                    if (message.Status == WorkerMessageStatus.Result &&
                        (message.RequestId == concurrentA || message.RequestId == concurrentB))
                    {
                        concurrentResults[message.RequestId] = message;
                    }
                }
                Require(concurrentResults.Count == 2, "worker did not complete concurrent requests");

                var refreshId = Guid.NewGuid();
                var cancelId = Guid.NewGuid();
                await SendAsync(process, WorkerProtocol.Request(
                    refreshId,
                    40,
                    WorkerProtocol.RefreshArchive,
                    new OpenArchiveRequest(fixture.Root, ForceRefresh: true, IgnoredFolders: ["my BACKUPS"]))).ConfigureAwait(false);
                await SendAsync(process, WorkerProtocol.Request(
                    cancelId,
                    41,
                    WorkerProtocol.Cancel,
                    new CancelRequest(refreshId))).ConfigureAwait(false);
                WorkerMessage? refreshTerminal = null;
                WorkerMessage? cancelTerminal = null;
                while (refreshTerminal is null || cancelTerminal is null)
                {
                    var message = await ReadMessageAsync(process).ConfigureAwait(false);
                    if (message.RequestId == refreshId && message.Status is WorkerMessageStatus.Result or WorkerMessageStatus.Cancelled or WorkerMessageStatus.Error)
                    {
                        refreshTerminal = message;
                    }
                    if (message.RequestId == cancelId && message.Status == WorkerMessageStatus.Result)
                    {
                        cancelTerminal = message;
                    }
                }
                Require(cancelTerminal.Payload?.GetProperty("accepted").GetBoolean() == true, "worker did not accept cooperative cancellation");
                Require(refreshTerminal.Status == WorkerMessageStatus.Cancelled, "cancelled refresh published a terminal result");

                var shutdown = WorkerProtocol.Request(
                    Guid.NewGuid(),
                    12,
                    WorkerProtocol.Shutdown,
                    new { });
                await SendAsync(process, shutdown).ConfigureAwait(false);
                var shutdownResult = await ReadMessageAsync(process).ConfigureAwait(false);
                Require(shutdownResult.Status == WorkerMessageStatus.Result, "worker shutdown was not acknowledged");
                await process.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(10)).ConfigureAwait(false);
                Require(process.ExitCode == 0, await process.StandardError.ReadToEndAsync().ConfigureAwait(false));
            }
            finally
            {
                if (!process.HasExited)
                {
                    process.Kill(entireProcessTree: true);
                    await process.WaitForExitAsync().ConfigureAwait(false);
                }
            }
        }
        finally
        {
            DeleteDirectory(cacheRoot);
        }
    }

    private static Task SendAsync(Process process, WorkerMessage message)
    {
        var json = JsonSerializer.Serialize(message, WorkerProtocol.JsonOptions);
        Require(Encoding.UTF8.GetByteCount(json) <= WorkerProtocol.MaximumMessageBytes, "test request exceeds protocol limit");
        return SendLineAsync(process, json);
    }

    private static async Task SendLineAsync(Process process, string line)
    {
        await process.StandardInput.WriteLineAsync(line).ConfigureAwait(false);
        await process.StandardInput.FlushAsync().ConfigureAwait(false);
    }

    private static async Task<WorkerMessage> ReadMessageAsync(Process process)
    {
        var line = await process.StandardOutput.ReadLineAsync()
            .WaitAsync(TimeSpan.FromSeconds(10)).ConfigureAwait(false);
        return JsonSerializer.Deserialize<WorkerMessage>(
            line ?? throw new EndOfStreamException("Worker stdout closed before a protocol response."),
            WorkerProtocol.JsonOptions) ?? throw new InvalidDataException("Worker returned an empty protocol response.");
    }

    private static async Task<WorkerMessage> ReadTerminalAsync(Process process, Guid requestId)
    {
        while (true)
        {
            var message = await ReadMessageAsync(process).ConfigureAwait(false);
            if (message.RequestId == requestId &&
                message.Status is WorkerMessageStatus.Result or WorkerMessageStatus.Cancelled or WorkerMessageStatus.Error)
            {
                return message;
            }
        }
    }

    private static string WorkerExecutable()
    {
        return Path.Combine(AppContext.BaseDirectory, "cdmw-full-archive-worker.exe");
    }

    private static string RepositoryRoot()
    {
        var current = new DirectoryInfo(Environment.CurrentDirectory);
        while (current is not null)
        {
            if (File.Exists(Path.Combine(current.FullName, "cdmw_app.py")) && Directory.Exists(Path.Combine(current.FullName, "native")))
            {
                return current.FullName;
            }
            current = current.Parent;
        }
        throw new DirectoryNotFoundException("Could not locate the CDMW repository root.");
    }

    private static string TempDirectory(string label)
    {
        var path = Path.Combine(Path.GetTempPath(), $"cdmw-full-archive-{label}-{Guid.NewGuid():N}");
        Directory.CreateDirectory(path);
        return path;
    }

    private static void DeleteDirectory(string path)
    {
        try
        {
            if (Directory.Exists(path))
            {
                Directory.Delete(path, recursive: true);
            }
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            // System temp cleanup is best effort after mapped-file tests.
        }
    }

    private static void Require(bool condition, string message)
    {
        if (!condition)
        {
            throw new InvalidOperationException(message);
        }
    }

    private static void Expect<TException>(Action action)
        where TException : Exception
    {
        try
        {
            action();
        }
        catch (TException)
        {
            return;
        }
        throw new InvalidOperationException($"Expected {typeof(TException).Name} was not raised.");
    }

    /// <summary>Runs an action that is expected to fail and returns its exception, or null.</summary>
    private static async Task<Exception?> CaptureAsync(Func<Task> action)
    {
        try
        {
            await action().ConfigureAwait(false);
            return null;
        }
        catch (Exception exception)
        {
            return exception;
        }
    }

    private static async Task ExpectAsync<TException>(Func<Task> action)
        where TException : Exception
    {
        try
        {
            await action().ConfigureAwait(false);
        }
        catch (TException)
        {
            return;
        }
        throw new InvalidOperationException($"Expected {typeof(TException).Name} was not raised.");
    }
}
