using System.Collections.Concurrent;
using System.Text;
using Cdmw.FullArchive.Contracts;

namespace Cdmw.FullArchive.Core;

public sealed class ArchiveLookupService(
    ArchiveSessionManager sessions,
    ArchiveCacheStore cache,
    NativeArchiveCore native)
{
    private const int FileVersion = 2;
    private const int MaximumPreviewCandidates = 4096;
    private const int MaximumPreviewLookupResults = MaximumPreviewCandidates + 1;
    private const int MaximumPreviewReferenceScans = 512;
    private static readonly byte[] Magic = "CDMWLKP2"u8.ToArray();
    private readonly ConcurrentDictionary<string, Lazy<Task<ArchiveLookupIndex>>> _indexes =
        new(StringComparer.OrdinalIgnoreCase);

    public async Task WarmAsync(
        string sessionId,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        var session = sessions.GetRequired(sessionId);
        cancellationToken.ThrowIfCancellationRequested();
        // Absorbs the wait for a cold archive's background dependency-index build,
        // which is why the worker starts this warmup as soon as an archive opens.
        var dependencyIndex = await session.DependencyIndexAsync(cancellationToken).ConfigureAwait(false);
        if (progress is not null)
        {
            await progress(new ProgressUpdate(
                dependencyIndex.RecordCount,
                dependencyIndex.RecordCount,
                "dependency_index_ready",
                "memory_mapped")).ConfigureAwait(false);
        }
    }

    public async Task<ArchiveLookupResult> ResolveAsync(
        ArchiveLookupRequest request,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        ArgumentNullException.ThrowIfNull(request);
        var session = sessions.GetRequired(request.SessionId);
        var limit = Math.Clamp(request.Limit, 1, 4096);
        var ids = new HashSet<long>();
        var incomplete = false;
        switch (request.Kind)
        {
            case ArchiveLookupKind.EntryIds:
                foreach (var id in request.EntryIds ?? [])
                {
                    if (id >= 0 && id < session.Index.EntryCount)
                    {
                        ids.Add(id);
                    }
                }
                break;
            case ArchiveLookupKind.Identities:
                foreach (var identity in request.Identities ?? [])
                {
                    incomplete |= AddIdentityMatches(session.Index, identity, ids, cancellationToken);
                }
                break;
            case ArchiveLookupKind.ExactPaths:
                foreach (var value in request.Values ?? [])
                {
                    if (!string.IsNullOrWhiteSpace(value))
                    {
                        incomplete |= AddExactPathMatches(session.Index, value, ids, cancellationToken);
                    }
                }
                break;
            case ArchiveLookupKind.Basenames:
                var basenameIndex = await session.DependencyIndexAsync(cancellationToken).ConfigureAwait(false);
                foreach (var value in request.Values ?? [])
                {
                    if (!string.IsNullOrWhiteSpace(value))
                    {
                        incomplete |= AddDependencyMatches(
                            basenameIndex.FindEntryIdsByBasename(
                                session.Index,
                                value,
                                MaximumPreviewLookupResults,
                                cancellationToken),
                            ids,
                            cancellationToken);
                    }
                }
                break;
            case ArchiveLookupKind.Extensions:
                var extensionIndex = await GetIndexAsync(session, cancellationToken, progress).ConfigureAwait(false);
                foreach (var value in request.Values ?? [])
                {
                    Add(extensionIndex.Extensions, NormalizeExtension(value), ids);
                }
                break;
            case ArchiveLookupKind.Roles:
                var roleIndex = await GetIndexAsync(session, cancellationToken, progress).ConfigureAwait(false);
                foreach (var role in request.Roles ?? [])
                {
                    Add(roleIndex.Roles, role.ToString(), ids);
                }
                break;
            default:
                throw new InvalidDataException("The archive lookup kind is not supported.");
        }

        if (!string.IsNullOrWhiteSpace(request.QueryId))
        {
            var compiled = session.GetRequiredQuery(request.QueryId);
            if (compiled.UsesIdentityOrder)
            {
                var directMatches = ids
                    .Where(entryId => entryId >= 0 && entryId < compiled.EntryCount)
                    .Order()
                    .ToArray();
                var directSelected = directMatches.Take(limit).ToArray();
                return new ArchiveLookupResult(
                    session.Id,
                    directSelected.Select(session.ReadEntry).ToArray(),
                    directMatches.LongLength,
                    incomplete || directMatches.LongLength > limit,
                    directSelected);
            }
            var matches = new List<(long Row, long EntryId)>();
            for (var row = 0L; row < compiled.EntryCount; row++)
            {
                if ((row & 0x1FFF) == 0)
                {
                    cancellationToken.ThrowIfCancellationRequested();
                }
                var entryId = compiled.EntryIdAt(row);
                if (ids.Contains(entryId))
                {
                    matches.Add((row, entryId));
                }
            }
            var selected = matches.Take(limit).ToArray();
            return new ArchiveLookupResult(
                session.Id,
                selected.Select(item => session.ReadEntry(item.EntryId)).ToArray(),
                matches.Count,
                incomplete || matches.Count > limit,
                selected.Select(static item => item.Row).ToArray());
        }

        var ordered = ids.Order().Take(limit + 1).ToArray();
        return new ArchiveLookupResult(
            session.Id,
            ordered.Take(limit).Select(session.ReadEntry).ToArray(),
            ids.Count,
            incomplete || ids.Count > limit,
            []);
    }

    public async Task<ArchiveAssociationResult> FindAssociationCandidatesAsync(
        ArchiveAssociationRequest request,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        ArgumentNullException.ThrowIfNull(request);
        var session = sessions.GetRequired(request.SessionId);
        var selected = session.ReadEntry(request.EntryId);
        var previewResolution = request.Purpose == ArchiveAssociationPurpose.Preview
            ? await ResolvePreviewAssociationEntryIdsAsync(
                request.SessionId,
                request.EntryId,
                cancellationToken,
                progress).ConfigureAwait(false)
            : null;
        var ids = previewResolution?.EntryIds ?? await ResolveAssociationEntryIdsAsync(
                request.SessionId,
                request.EntryId,
                cancellationToken,
                progress).ConfigureAwait(false);
        var limit = Math.Clamp(request.Limit, 1, 4096);
        var ranked = ids
            .Select(session.ReadEntry)
            .OrderByDescending(entry => AssociationScore(selected, entry))
            .ThenBy(static entry => entry.Path, StringComparer.OrdinalIgnoreCase)
            .Take(limit + 1)
            .ToArray();
        return new ArchiveAssociationResult(
            session.Id,
            selected.EntryId,
            ranked.Take(limit).ToArray(),
            ids.Count,
            previewResolution?.Incomplete == true || ids.Count > limit);
    }

    internal async Task<IReadOnlyList<long>> ResolveAssociationEntryIdsAsync(
        string sessionId,
        long entryId,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        var session = sessions.GetRequired(sessionId);
        var selected = session.ReadEntry(entryId);
        var index = await GetIndexAsync(session, cancellationToken, progress).ConfigureAwait(false);
        var ids = new HashSet<long>();
        AddCancellable(index.Stems, Path.GetFileNameWithoutExtension(selected.Path), ids, cancellationToken);
        var folder = NormalizePath(Path.GetDirectoryName(selected.Path.Replace('/', Path.DirectorySeparatorChar)) ?? string.Empty);
        AddCancellable(index.Folders, folder, ids, cancellationToken);
        ids.Remove(selected.EntryId);
        cancellationToken.ThrowIfCancellationRequested();
        return ids.Order().ToArray();
    }

    private async Task<PreviewAssociationResolution> ResolvePreviewAssociationEntryIdsAsync(
        string sessionId,
        long entryId,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        var session = sessions.GetRequired(sessionId);
        var selected = session.ReadEntry(entryId);
        var dependencyIndex = await session.DependencyIndexAsync(cancellationToken).ConfigureAwait(false);
        var assembleHead = selected.Extension == ".pac"
            && NormalizePath(selected.Path).Contains("/head/head/", StringComparison.OrdinalIgnoreCase);
        var ids = new HashSet<long>();
        var incomplete = AddDependencyMatches(
            dependencyIndex.FindEntryIdsByStem(
                session.Index,
                Path.GetFileNameWithoutExtension(selected.Path),
                MaximumPreviewLookupResults,
                cancellationToken),
            ids,
            cancellationToken);
        incomplete |= AddPreviewCompanionPaths(selected, session.Index, ids, cancellationToken);
        var familySkeletonDescriptorIds = new HashSet<long>();
        incomplete |= AddPreviewPabCandidates(selected, dependencyIndex, session.Index, ids, familySkeletonDescriptorIds, cancellationToken);

        var scanIds = new List<long>();
        var queuedIds = new HashSet<long>();
        var pbdNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var pbdConfigIds = new HashSet<long>();
        var pbdMaterials = new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        var pbdPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var pbdMaterialCount = 0;
        var pbdConfigRequested = false;
        void QueueReferenceScan(long candidateId)
        {
            cancellationToken.ThrowIfCancellationRequested();
            var candidate = session.ReadEntry(candidateId);
            if (queuedIds.Add(candidateId)
                && (ShouldScanPreviewReferences(candidate, selected.EntryId)
                    || (assembleHead && candidate.Extension == ".pac")))
            {
                scanIds.Add(candidateId);
            }
        }
        QueueReferenceScan(selected.EntryId);
        foreach (var candidateId in ids.Order()) QueueReferenceScan(candidateId);
        for (var scanIndex = 0; scanIndex < scanIds.Count; scanIndex++)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (scanIndex >= MaximumPreviewReferenceScans || ids.Count >= MaximumPreviewLookupResults)
            {
                incomplete = true;
                break;
            }
            var entry = session.ReadEntry(scanIds[scanIndex]);
            if (assembleHead && entry.EntryId != selected.EntryId && entry.Extension == ".pac")
            {
                // Follow the material sidecars of explicitly referenced eyes
                // and teeth too; otherwise the prepared set lacks their DDS.
                incomplete |= AddDependencyMatches(
                    dependencyIndex.FindEntryIdsByStem(session.Index,
                        Path.GetFileNameWithoutExtension(entry.Path),
                        MaximumPreviewLookupResults, cancellationToken), ids, cancellationToken);
                incomplete |= AddPreviewCompanionPaths(entry, session.Index, ids, cancellationToken);
            }
            var maximumBytes = entry.EntryId == selected.EntryId
                ? 512L * 1024 * 1024
                : 64L * 1024 * 1024;
            if (entry.OriginalSize is <= 0 || entry.OriginalSize > maximumBytes)
            {
                incomplete = true;
                continue;
            }
            if (progress is not null)
            {
                await progress(new ProgressUpdate(
                    scanIndex,
                    scanIds.Count,
                    "preview_association_scan",
                    entry.Path)).ConfigureAwait(false);
            }
            var decoded = await Task.Run(() => native.Decode(entry), cancellationToken).ConfigureAwait(false);
            if (pbdConfigIds.Contains(entry.EntryId))
            {
                // The shared catalogue names every profile. Only profiles used
                // by this dependency graph belong in the prepared snapshot.
                var extracted = ArchivePbdMaterialReferences.Materials(decoded.Bytes, cancellationToken);
                incomplete |= extracted.Incomplete;
                foreach (var (name, paths) in extracted.Materials)
                {
                    if (pbdMaterialCount >= MaximumPreviewLookupResults) { incomplete = true; break; }
                    if (!pbdMaterials.TryGetValue(name, out var known)) pbdMaterials[name] = known = new(StringComparer.OrdinalIgnoreCase);
                    foreach (var path in paths)
                    {
                        if (pbdMaterialCount >= MaximumPreviewLookupResults) { incomplete = true; break; }
                        if (known.Add(path)) pbdMaterialCount++;
                    }
                }
            }
            else
            {
                var includeMaterialBasenameHints = (entry.EntryId == selected.EntryId || assembleHead)
                    && entry.Extension is ".pac" or ".pam" or ".pamlod";
                var extracted = ArchivePreviewReferenceScanner.Extract(decoded.Bytes, cancellationToken, includeMaterialBasenameHints);
                incomplete |= extracted.Truncated;
                foreach (var token in extracted.Tokens)
                {
                    // A family body descriptor supplies rig authority only.
                    // Its body shape/materials must not become the head's inputs.
                    if (familySkeletonDescriptorIds.Contains(entry.EntryId)
                        && !token.EndsWith(".pab", StringComparison.OrdinalIgnoreCase)) continue;
                    if (ids.Count >= MaximumPreviewLookupResults)
                    {
                        incomplete = true;
                        break;
                    }
                    incomplete |= AddPreviewReference(session, dependencyIndex, token, ids, cancellationToken);
                }
                if (entry.EntryId == selected.EntryId && entry.Extension == ".paac")
                {
                    var chart = ArchiveAnimationReferences.ChartResourcePaths(decoded.Bytes, cancellationToken);
                    incomplete |= chart.Truncated;
                    foreach (var chartPath in chart.Paths)
                    {
                        if (ids.Count >= MaximumPreviewLookupResults) { incomplete = true; break; }
                        incomplete |= AddExactPathMatches(session.Index, chartPath, ids, cancellationToken);
                    }
                }
                if (!familySkeletonDescriptorIds.Contains(entry.EntryId)
                    && entry.Extension is ".xml" or ".pac_xml" or ".prefabdata_xml" or ".material")
                {
                    var references = ArchivePbdMaterialReferences.Names(decoded.Bytes, cancellationToken);
                    incomplete |= references.Incomplete;
                    foreach (var name in references.Names)
                    {
                        if (pbdNames.Count >= MaximumPreviewLookupResults && !pbdNames.Contains(name)) { incomplete = true; break; }
                        pbdNames.Add(name);
                    }
                }
            }
            if (pbdNames.Count > 0 && !pbdConfigRequested)
            {
                pbdConfigRequested = true;
                incomplete |= AddExactPathMatches(session.Index, ArchivePbdMaterialReferences.ConfigPath, pbdConfigIds, cancellationToken);
                incomplete |= AddDependencyMatches(new ArchiveDependencyLookupResult(pbdConfigIds.ToArray(), false), ids, cancellationToken);
            }
            foreach (var name in pbdNames)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (!pbdMaterials.TryGetValue(name, out var paths)) continue;
                foreach (var path in paths)
                {
                    if (ids.Count >= MaximumPreviewLookupResults) { incomplete = true; break; }
                    if (pbdPaths.Add(path)) incomplete |= AddExactPathMatches(session.Index, path, ids, cancellationToken);
                }
            }
            // Material documents can name other material documents. Follow those
            // references once, within the same limits, before calling the set complete.
            foreach (var candidateId in ids.Order()) QueueReferenceScan(candidateId);
        }
        ids.Remove(selected.EntryId);
        cancellationToken.ThrowIfCancellationRequested();
        return new PreviewAssociationResolution(ids.Order().ToArray(), incomplete);
    }

    public async Task<ArchiveFacetsResult> FacetsAsync(
        string sessionId,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        var session = sessions.GetRequired(sessionId);
        cancellationToken.ThrowIfCancellationRequested();
        var dependencyIndex = await session.DependencyIndexAsync(cancellationToken).ConfigureAwait(false);
        return dependencyIndex.CreateFacets(session.Id);
    }

    private Task<ArchiveLookupIndex> GetIndexAsync(
        ArchiveSession session,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        var lazy = _indexes.GetOrAdd(
            session.GenerationPath,
            _ => new Lazy<Task<ArchiveLookupIndex>>(
                () => LoadOrBuildAsync(session, cancellationToken, progress),
                LazyThreadSafetyMode.ExecutionAndPublication));
        return AwaitIndexAsync(session.GenerationPath, lazy, cancellationToken);
    }

    private async Task<ArchiveLookupIndex> LoadOrBuildAsync(
        ArchiveSession session,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        var path = Path.Combine(session.GenerationPath, "lookups.bin");
        if (File.Exists(path))
        {
            try
            {
                return await Task.Run(() => Load(path, session.Index.EntryCount), cancellationToken).ConfigureAwait(false);
            }
            catch (Exception exception) when (exception is IOException or InvalidDataException or UnauthorizedAccessException)
            {
                TryDelete(path);
            }
        }

        var built = await Task.Run(
            () => Build(session, cancellationToken, progress),
            CancellationToken.None).ConfigureAwait(false);
        cancellationToken.ThrowIfCancellationRequested();
        await WriteAsync(path, session.Index.EntryCount, built, cancellationToken).ConfigureAwait(false);
        cache.RequestMaintenance();
        return built;
    }

    private static ArchiveLookupIndex Build(
        ArchiveSession session,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        var index = new ArchiveLookupIndex();
        var total = session.Index.EntryCount;
        Publish(progress, new ProgressUpdate(0, total, "lookups_build"));
        for (long entryId = 0; entryId < total; entryId++)
        {
            if ((entryId & 0x1FFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
                Publish(progress, new ProgressUpdate(entryId, total, "lookups_build"));
            }
            var entry = session.ReadEntry(entryId);
            Add(index.Paths, NormalizePath(entry.Path), entryId);
            Add(index.Basenames, entry.Name, entryId);
            Add(index.Stems, Path.GetFileNameWithoutExtension(entry.Path), entryId);
            Add(index.Extensions, entry.Extension, entryId);
            Add(index.Roles, entry.Role.ToString(), entryId);
            Add(index.Packages, entry.Package, entryId);
            Add(index.Categories, entry.Category, entryId);
            var folder = NormalizePath(Path.GetDirectoryName(entry.Path.Replace('/', Path.DirectorySeparatorChar)) ?? string.Empty);
            Add(index.Folders, folder, entryId);
            Add(index.Identities, IdentityKey(entry.Identity), entryId);
        }
        Publish(progress, new ProgressUpdate(total, total, "lookups_complete"));
        return index;
    }

    private static async Task WriteAsync(
        string destination,
        long entryCount,
        ArchiveLookupIndex index,
        CancellationToken cancellationToken)
    {
        var staging = Path.Combine(
            Path.GetDirectoryName(destination)!,
            $".{Path.GetFileName(destination)}.{Guid.NewGuid():N}.tmp");
        try
        {
            await using (var stream = new FileStream(
                staging,
                FileMode.CreateNew,
                FileAccess.Write,
                FileShare.None,
                128 * 1024,
                FileOptions.Asynchronous | FileOptions.WriteThrough))
            using (var writer = new BinaryWriter(stream, Encoding.UTF8, leaveOpen: true))
            {
                writer.Write(Magic);
                writer.Write(FileVersion);
                writer.Write(entryCount);
                foreach (var map in index.AllMaps)
                {
                    WriteMap(writer, map);
                }
                writer.Flush();
                await stream.FlushAsync(cancellationToken).ConfigureAwait(false);
                stream.Flush(flushToDisk: true);
            }
            cancellationToken.ThrowIfCancellationRequested();
            File.Move(staging, destination, overwrite: true);
        }
        finally
        {
            TryDelete(staging);
        }
    }

    private static ArchiveLookupIndex Load(string path, long expectedEntryCount)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        using var reader = new BinaryReader(stream, Encoding.UTF8, leaveOpen: false);
        if (!reader.ReadBytes(Magic.Length).AsSpan().SequenceEqual(Magic) ||
            reader.ReadInt32() != FileVersion ||
            reader.ReadInt64() != expectedEntryCount)
        {
            throw new InvalidDataException("Archive lookup index header is invalid.");
        }
        var index = new ArchiveLookupIndex();
        foreach (var map in index.AllMaps)
        {
            ReadMap(reader, map, expectedEntryCount);
        }
        if (stream.Position != stream.Length)
        {
            throw new InvalidDataException("Archive lookup index has trailing data.");
        }
        return index;
    }

    private static void WriteMap(BinaryWriter writer, Dictionary<string, List<long>> map)
    {
        writer.Write(map.Count);
        foreach (var pair in map.OrderBy(static pair => pair.Key, StringComparer.OrdinalIgnoreCase))
        {
            writer.Write(pair.Key);
            writer.Write(pair.Value.Count);
            foreach (var entryId in pair.Value)
            {
                writer.Write(entryId);
            }
        }
    }

    private static void ReadMap(BinaryReader reader, Dictionary<string, List<long>> map, long entryCount)
    {
        var keyCount = reader.ReadInt32();
        if (keyCount < 0 || keyCount > entryCount + 1)
        {
            throw new InvalidDataException("Archive lookup key count is invalid.");
        }
        for (var keyIndex = 0; keyIndex < keyCount; keyIndex++)
        {
            var key = reader.ReadString();
            var count = reader.ReadInt32();
            if (count < 0 || count > entryCount)
            {
                throw new InvalidDataException("Archive lookup posting count is invalid.");
            }
            var postings = new List<long>(count);
            for (var index = 0; index < count; index++)
            {
                var entryId = reader.ReadInt64();
                if (entryId < 0 || entryId >= entryCount)
                {
                    throw new InvalidDataException("Archive lookup posting is outside the index.");
                }
                postings.Add(entryId);
            }
            map.Add(key, postings);
        }
    }

    private static bool AddPreviewCompanionPaths(
        ArchiveEntryDto selected,
        ArchiveIndex index,
        HashSet<long> ids,
        CancellationToken cancellationToken)
    {
        var incomplete = false;
        var path = NormalizePath(selected.Path);
        var candidates = new List<string>();
        if (path.EndsWith(".pam", StringComparison.OrdinalIgnoreCase))
        {
            var stem = path[..^4];
            candidates.Add(stem + ".pamlod");
            if (stem.EndsWith("_breakable", StringComparison.OrdinalIgnoreCase))
            {
                candidates.Add(stem[..^10] + ".pamlod");
            }
        }
        else if (path.EndsWith(".pamlod", StringComparison.OrdinalIgnoreCase))
        {
            candidates.Add(path[..^7] + ".pam");
        }
        else if (path.EndsWith(".imp", StringComparison.OrdinalIgnoreCase))
        {
            // A tree impostor's colour and depth atlases sit beside it under its name.
            var stem = path[..^4];
            candidates.Add(stem + "_impostor_color.dds");
            candidates.Add(stem + "_impostor_depth.dds");
        }
        else if (selected.Extension == ".pac" && path.StartsWith("character/model/2_mon/", StringComparison.OrdinalIgnoreCase))
        {
            // Some whole-body PACs omit the "nude" component present in their
            // prefab name. Follow the exact sibling descriptor for that variant.
            var stem = Path.GetFileNameWithoutExtension(path);
            var separator = stem.LastIndexOf('_');
            var folder = path[..path.LastIndexOf('/')];
            if (separator > 0 && stem[(separator + 1)..].Length > 0 && stem[(separator + 1)..].All(char.IsDigit)
                && stem[..separator] == folder[(folder.LastIndexOf('/') + 1)..])
            {
                candidates.Add(folder.Replace("character/model/", "character/prefab/", StringComparison.OrdinalIgnoreCase)
                    + "/" + stem[..separator] + "_nude" + stem[separator..] + ".prefabdata_xml");
            }
        }
        if (selected.Extension is ".pac" or ".pam" or ".pamlod" or ".pat")
        {
            candidates.Add("character/identityskeleton.pab");
        }
        candidates.AddRange(ArchiveAnimationReferences.ClipCompanionPaths(path));
        foreach (var candidate in candidates)
        {
            incomplete |= AddExactPathMatches(index, candidate, ids, cancellationToken);
        }
        return incomplete;
    }

    private static bool AddPreviewPabCandidates(
        ArchiveEntryDto selected,
        ArchiveDependencyIndex dependencyIndex,
        ArchiveIndex index,
        HashSet<long> ids,
        HashSet<long> familySkeletonDescriptorIds,
        CancellationToken cancellationToken)
    {
        var path = NormalizePath(selected.Path);
        if (selected.Extension != ".pac" || !path.StartsWith("character/model/", StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }
        var basenames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void Add(string value)
        {
            var candidate = value.Trim();
            if (candidate.Length > 0)
            {
                basenames.Add(candidate.EndsWith(".pab", StringComparison.OrdinalIgnoreCase) ? candidate : candidate + ".pab");
            }
        }

        var stem = Path.GetFileNameWithoutExtension(path);
        Add(stem);
        var tokens = stem.Split('_', StringSplitOptions.RemoveEmptyEntries);
        if (tokens.Length >= 3 && tokens[0].Equals("cd", StringComparison.OrdinalIgnoreCase))
        {
            Add(string.Join('_', tokens.Take(3)));
            Add(string.Join('_', tokens.Skip(1).Take(2)));
        }
        var rigOffset = tokens.Length > 0 && tokens[0].Equals("cd", StringComparison.OrdinalIgnoreCase) ? 1 : 0;
        if (tokens.Length > rigOffset + 1 && tokens[rigOffset + 1].Length == 2 && tokens[rigOffset + 1].All(char.IsDigit))
        {
            var family = tokens[rigOffset] + "_" + tokens[rigOffset + 1];
            Add(family);
            Add("cd_" + family);
        }
        foreach (var segment in path.Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            // NPC armor names can carry the player rig family inside the stem.
            // Deliver those PAB candidates so the mesh loader can verify the
            // palette instead of receiving only identityskeleton.pab.
            foreach (var token in segment.Split('_', StringSplitOptions.RemoveEmptyEntries))
            {
                if (token.Length is >= 3 and <= 5 && token[0] == 'p' && token.All(char.IsLetter))
                {
                    Add(token + "_01");
                }
            }
            var separator = segment.IndexOf('_');
            if (separator > 0)
            {
                var prefix = segment[..separator];
                var family = segment[(separator + 1)..];
                if (prefix.All(char.IsDigit) && family.Length is >= 2 and <= 5 && family.All(char.IsLetter))
                {
                    Add(family + "_01");
                }
            }
            if (segment.StartsWith("cd_m", StringComparison.OrdinalIgnoreCase))
            {
                Add(segment);
            }
        }
        var parts = path.Split('/');
        var (playerFamily, playerFolders) = PlayerFamilyForModel(parts);
        if (playerFamily.Length > 0 && parts[2] == "3_npc")
        {
            // NPC equipment ships no PAB: it is worn by NPCs built on the player
            // rig of their race (nhm on phm_01, ntm on ptm_01). Orc, dwarf and
            // goblin rigs are named only by their player family's body
            // descriptor, added below.
            Add(playerFamily + "_01");
            foreach (var rig in NpcExtraPlayerRigs.GetValueOrDefault(parts[3].Split('_', 2)[1], []))
            {
                Add(rig);
            }
        }
        Add("identityskeleton");
        var incomplete = false;
        foreach (var basename in basenames)
        {
            incomplete |= AddDependencyMatches(
                dependencyIndex.FindEntryIdsByBasename(index, basename, MaximumPreviewLookupResults, cancellationToken),
                ids,
                cancellationToken);
        }
        // Heads and NPC equipment can name no skeleton, while the player family's
        // base-body descriptor names a shared rig (for example a dwarf woman's
        // phw_01.pab). Keep that descriptor in the bounded closure so its rig is
        // prepared too. The mesh resolver still verifies the PAC palette against
        // the PAB and settles rig ties with the descriptor.
        var descriptorPaths = playerFolders.SelectMany(folder => new[] { "", "cd_" }.Select(prefix =>
            $"character/prefab/1_pc/{folder}/nude/{prefix}{playerFamily}_00_nude_00_0001.prefabdata_xml")).ToList();
        if (parts.Length >= 6 && parts[2] == "2_mon"
            && dependencyIndex.FindEntryIdsByBasename(index, parts[4] + ".pab", 1, cancellationToken).EntryIds.Count == 0)
        {
            // A humanoid boss's outfit pieces ship no PAB and name none; the nude
            // prefab of the same character names the rig all of them are built on.
            // A character with a PAB of its own keeps that one.
            descriptorPaths.Add($"character/prefab/2_mon/{parts[3]}/{parts[4]}/{parts[4]}_nude_0001.prefabdata_xml");
        }
        foreach (var descriptorPath in descriptorPaths)
        {
            var descriptors = new HashSet<long>();
            incomplete |= AddExactPathMatches(index, descriptorPath, descriptors, cancellationToken);
            foreach (var descriptorId in descriptors)
            {
                if (ids.Contains(descriptorId)) continue;
                if (ids.Count >= MaximumPreviewLookupResults) { incomplete = true; break; }
                ids.Add(descriptorId);
                familySkeletonDescriptorIds.Add(descriptorId);
            }
        }
        return incomplete;
    }

    /// <summary>
    /// NPC families without a player family of the same name, and the player family
    /// (with its prefab folder) whose body they wear. Keep in step with
    /// <c>npc_player_family</c> in <c>cdmw/modding/skeleton_parser.py</c>.
    /// </summary>
    private static readonly Dictionary<string, (string Family, string Folder)> NpcPlayerFamilyAliases =
        new(StringComparer.OrdinalIgnoreCase)
        {
            ["ndem"] = ("phm", "01_phm"),
            ["ntw"] = ("phw", "02_phw"),
        };

    /// <summary>
    /// Further player rigs an NPC family's equipment can be skinned to. Some demon
    /// gear carries the PDEM calf bones that only ppdm_01.pab holds.
    /// </summary>
    private static readonly Dictionary<string, string[]> NpcExtraPlayerRigs =
        new(StringComparer.OrdinalIgnoreCase)
        {
            ["ndem"] = ["ppdm_01"],
        };

    /// <summary>
    /// The player family whose body descriptor names the rig of a model under
    /// <c>character/model/1_pc</c> or <c>character/model/3_npc</c>, with the prefab
    /// folders it can sit in (prefab folders pad the family number), or none.
    /// </summary>
    private static (string Family, string[] Folders) PlayerFamilyForModel(string[] parts)
    {
        if (parts.Length < 5 || parts[2] is not ("1_pc" or "3_npc"))
        {
            return ("", []);
        }
        var familyParts = parts[3].Split('_', 2);
        if (familyParts.Length != 2 || !int.TryParse(familyParts[0], out var number)
            || familyParts[1].Length is < 2 or > 5 || !familyParts[1].All(char.IsLetter))
        {
            return ("", []);
        }
        var family = familyParts[1];
        if (parts[2] == "1_pc")
        {
            return (family, new[] { parts[3], $"{number:D2}_{family}" }.Distinct().ToArray());
        }
        if (NpcPlayerFamilyAliases.TryGetValue(family, out var alias))
        {
            return (alias.Family, [alias.Folder]);
        }
        if (family[0] is not ('n' or 'N'))
        {
            return ("", []);
        }
        // NPC and player families share their number: 5_nom is worn on 05_pom's body.
        var player = "p" + family[1..];
        return (player, new[] { $"{number}_{player}", $"{number:D2}_{player}" }.Distinct().ToArray());
    }

    private static bool ShouldScanPreviewReferences(ArchiveEntryDto entry, long selectedEntryId)
    {
        if (entry.EntryId == selectedEntryId)
        {
            // Pixels, samples and frames name no other files. Read as text they
            // yield thousands of accidental "paths", enough to make the lookup
            // incomplete, and reading them costs a full decode of the file.
            return ArchiveEntryClassifier.ClassifyExtensionCategory(entry.Extension)
                is not (ArchiveExtensionCategory.TextureImage or ArchiveExtensionCategory.AudioVideo);
        }
        return entry.Extension is
            ".xml" or ".pami" or ".pac_xml" or ".pam_xml" or ".pamlod_xml" or ".app_xml" or
            ".material" or ".meshinfo" or ".prefab" or ".prefabdata_xml" or
            ".pappt" or ".pamhc" or ".seqmt";
    }

    private static bool AddPreviewReference(
        ArchiveSession session,
        ArchiveDependencyIndex dependencyIndex,
        string token,
        HashSet<long> ids,
        CancellationToken cancellationToken)
    {
        var incomplete = false;
        var normalized = NormalizePath(token);
        var referencePaths = new List<string> { normalized };
        if (normalized.EndsWith("_sp.dds", StringComparison.OrdinalIgnoreCase))
        {
            referencePaths.Add(normalized[..^7] + ".dds");
        }
        else if (normalized.EndsWith("_n.dds", StringComparison.OrdinalIgnoreCase))
        {
            referencePaths.Add(normalized[..^6] + ".dds");
        }
        else if (normalized.EndsWith(".pamt", StringComparison.OrdinalIgnoreCase)
            && (normalized.StartsWith("character/model/", StringComparison.OrdinalIgnoreCase)
                || normalized.StartsWith("1_pc/", StringComparison.OrdinalIgnoreCase)))
        {
            // Some head families share another family's rig and name only its
            // morph set. Deliver the matching PAB as a candidate; the appearance
            // resolver must validate the PAC palette before using that skeleton.
            referencePaths.Add(normalized[..^5] + ".pab");
        }
        foreach (var referencePath in referencePaths)
        {
            incomplete |= AddExactPathMatches(session.Index, referencePath, ids, cancellationToken);
            var separatorPath = referencePath.Replace('/', Path.DirectorySeparatorChar);
            incomplete |= AddDependencyMatches(
                dependencyIndex.FindEntryIdsByBasename(
                    session.Index,
                    Path.GetFileName(separatorPath),
                    MaximumPreviewLookupResults,
                    cancellationToken),
                ids,
                cancellationToken);

            var slash = referencePath.IndexOf('/');
            if (slash <= 0)
            {
                continue;
            }
            var firstSegment = referencePath[..slash];
            if (firstSegment.All(char.IsDigit) || firstSegment.StartsWith("dmm", StringComparison.OrdinalIgnoreCase))
            {
                incomplete |= AddExactPathMatches(
                    session.Index,
                    referencePath[(slash + 1)..],
                    ids,
                    cancellationToken);
            }
        }
        return incomplete;
    }

    private static bool AddExactPathMatches(
        ArchiveIndex index,
        string path,
        HashSet<long> destination,
        CancellationToken cancellationToken)
    {
        var matches = index.FindEntriesByPath(path, MaximumPreviewLookupResults + 1);
        var incomplete = matches.Count > MaximumPreviewLookupResults;
        foreach (var entry in matches.Take(MaximumPreviewLookupResults))
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (!destination.Contains(entry.EntryId) && destination.Count >= MaximumPreviewLookupResults)
            {
                incomplete = true;
                break;
            }
            destination.Add(entry.EntryId);
        }
        return incomplete;
    }

    private static bool AddIdentityMatches(
        ArchiveIndex index,
        ArchiveDurableIdentity identity,
        HashSet<long> destination,
        CancellationToken cancellationToken)
    {
        if (string.IsNullOrWhiteSpace(identity.NormalizedPath))
        {
            return false;
        }
        var matches = index.FindEntriesByPath(identity.NormalizedPath, MaximumPreviewLookupResults + 1);
        var incomplete = matches.Count > MaximumPreviewLookupResults;
        var identityKey = IdentityKey(identity);
        foreach (var entry in matches.Take(MaximumPreviewLookupResults))
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (!StringComparer.OrdinalIgnoreCase.Equals(IdentityKey(entry.Identity), identityKey))
            {
                continue;
            }
            if (!destination.Contains(entry.EntryId) && destination.Count >= MaximumPreviewLookupResults)
            {
                return true;
            }
            destination.Add(entry.EntryId);
        }
        return incomplete;
    }

    private static bool AddDependencyMatches(
        ArchiveDependencyLookupResult matches,
        HashSet<long> destination,
        CancellationToken cancellationToken)
    {
        var incomplete = matches.Truncated;
        for (var index = 0; index < matches.EntryIds.Count; index++)
        {
            if ((index & 0x1FFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
            }
            var entryId = matches.EntryIds[index];
            if (!destination.Contains(entryId) && destination.Count >= MaximumPreviewLookupResults)
            {
                incomplete = true;
                break;
            }
            destination.Add(entryId);
        }
        return incomplete;
    }

    private static int AssociationScore(ArchiveEntryDto selected, ArchiveEntryDto candidate)
    {
        var score = 0;
        if (Path.GetFileNameWithoutExtension(selected.Path)
            .Equals(Path.GetFileNameWithoutExtension(candidate.Path), StringComparison.OrdinalIgnoreCase))
        {
            score += 100;
        }
        if (Path.GetDirectoryName(selected.Path.Replace('/', Path.DirectorySeparatorChar))
            ?.Equals(
                Path.GetDirectoryName(candidate.Path.Replace('/', Path.DirectorySeparatorChar)),
                StringComparison.OrdinalIgnoreCase) == true)
        {
            score += 25;
        }
        if (selected.Package.Equals(candidate.Package, StringComparison.OrdinalIgnoreCase))
        {
            score += 10;
        }
        return score;
    }

    private static string IdentityKey(ArchiveDurableIdentity identity) =>
        $"{NormalizePath(identity.NormalizedPath)}\u001f{NormalizePath(identity.SourcePamt)}\u001f{identity.PazIndex}\u001f{identity.ArchiveOffset}";

    private static string NormalizePath(string value) => value.Replace('\\', '/').Trim('/').ToLowerInvariant();

    private static string NormalizeExtension(string value)
    {
        var normalized = value.Trim().ToLowerInvariant();
        return normalized.StartsWith('.') ? normalized : "." + normalized;
    }

    private static void Add(Dictionary<string, List<long>> map, string key, long entryId)
    {
        if (!map.TryGetValue(key, out var postings))
        {
            postings = [];
            map[key] = postings;
        }
        postings.Add(entryId);
    }

    private static void Add(Dictionary<string, List<long>> map, string key, HashSet<long> destination)
    {
        if (map.TryGetValue(key, out var postings))
        {
            destination.UnionWith(postings);
        }
    }

    private static void AddCancellable(
        Dictionary<string, List<long>> map,
        string key,
        HashSet<long> destination,
        CancellationToken cancellationToken)
    {
        if (!map.TryGetValue(key, out var postings))
        {
            return;
        }
        for (var index = 0; index < postings.Count; index++)
        {
            if ((index & 0x1FFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
            }
            destination.Add(postings[index]);
        }
    }

    private async Task<ArchiveLookupIndex> AwaitIndexAsync(
        string generationPath,
        Lazy<Task<ArchiveLookupIndex>> lazy,
        CancellationToken cancellationToken)
    {
        try
        {
            return await lazy.Value.WaitAsync(cancellationToken).ConfigureAwait(false);
        }
        catch
        {
            if (lazy.IsValueCreated && (lazy.Value.IsCanceled || lazy.Value.IsFaulted))
            {
                if (_indexes.TryGetValue(generationPath, out var current) && ReferenceEquals(current, lazy))
                {
                    _indexes.TryRemove(generationPath, out _);
                }
            }
            throw;
        }
    }

    private static void Publish(Func<ProgressUpdate, Task>? progress, ProgressUpdate update) =>
        progress?.Invoke(update).GetAwaiter().GetResult();

    private static void TryDelete(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            // A later cache prune can remove a stale secondary index.
        }
    }

    private sealed record PreviewAssociationResolution(
        IReadOnlyList<long> EntryIds,
        bool Incomplete);

    private sealed class ArchiveLookupIndex
    {
        public Dictionary<string, List<long>> Paths { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Basenames { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Stems { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Extensions { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Roles { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Packages { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Folders { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Categories { get; } = new(StringComparer.OrdinalIgnoreCase);
        public Dictionary<string, List<long>> Identities { get; } = new(StringComparer.OrdinalIgnoreCase);

        public IEnumerable<Dictionary<string, List<long>>> AllMaps
        {
            get
            {
                yield return Paths;
                yield return Basenames;
                yield return Stems;
                yield return Extensions;
                yield return Roles;
                yield return Packages;
                yield return Folders;
                yield return Categories;
                yield return Identities;
            }
        }
    }
}
