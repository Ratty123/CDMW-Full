using System.Text.RegularExpressions;
using Cdmw.FullArchive.Contracts;

namespace Cdmw.FullArchive.Core;

public sealed partial class ArchiveQueryService(ArchiveSessionManager sessions)
{
    private const int MaximumBoundedEntryIds = 4096;
    public Task<ArchiveQueryHandle> CreateAsync(
        ArchiveQuery query,
        long generation,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        ArgumentNullException.ThrowIfNull(query);
        var session = sessions.GetRequired(query.SessionId);
        return Task.Run(
            () => Compile(session, query, generation, cancellationToken, progress),
            CancellationToken.None);
    }

    public ArchivePage FetchPage(string sessionId, FetchPageRequest request)
    {
        ArgumentNullException.ThrowIfNull(request);
        var session = sessions.GetRequired(sessionId);
        var compiled = session.GetRequiredQuery(request.QueryId);
        var pageStart = Math.Max(0, request.PageStart);
        var pageSize = Math.Clamp(request.PageSize, 1, WorkerProtocol.MaximumPageSize);
        var available = Math.Max(0L, compiled.EntryCount - pageStart);
        var count = (int)Math.Min(pageSize, available);
        var rows = new ArchiveEntryDto[count];
        for (var index = 0; index < count; index++)
        {
            rows[index] = session.ReadEntry(compiled.EntryIdAt(pageStart + index));
        }
        return new ArchivePage(
            session.Id,
            compiled.QueryId,
            compiled.Generation,
            compiled.EntryCount,
            pageStart,
            rows);
    }

    /// <summary>How many files of each category a query matched, or null when it matched every file.</summary>
    public IReadOnlyList<ArchiveFacet>? CountCategories(
        string sessionId, string queryId, CancellationToken cancellationToken = default)
    {
        var session = sessions.GetRequired(sessionId);
        var compiled = session.GetRequiredQuery(queryId);
        if (compiled.EntryCount == session.Index.EntryCount)
        {
            return null;
        }
        var counts = new Dictionary<string, long>(StringComparer.Ordinal);
        for (long row = 0; row < compiled.EntryCount; row++)
        {
            if ((row & 0xFFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
            }
            var extension = Path.GetExtension(ReadRowPath(session, compiled, row)).ToLowerInvariant();
            counts[extension] = counts.GetValueOrDefault(extension) + 1;
        }
        return counts
            .GroupBy(static pair => ArchiveEntryClassifier.ClassifyExtensionCategory(pair.Key).ToString())
            .Select(static group => new ArchiveFacet(group.Key, group.Key, group.Sum(static pair => pair.Value)))
            .OrderByDescending(static facet => facet.Count)
            .ThenBy(static facet => facet.Key, StringComparer.OrdinalIgnoreCase)
            .ToArray();
    }

    public ArchiveChildrenResult FetchChildren(
        string sessionId,
        ArchiveChildrenRequest request,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(request);
        var session = sessions.GetRequired(sessionId);
        var compiled = string.IsNullOrWhiteSpace(request.QueryId)
            ? null
            : session.GetRequiredQuery(request.QueryId);
        var limit = Math.Clamp(request.Limit, 1, WorkerProtocol.MaximumPageSize);
        var offset = Math.Max(0, request.Offset);
        var parent = NormalizeFolder(request.ParentPath);
        var listing = CanWalkSortedRange(request, compiled)
            ? ListChildrenBySortedRange(session, compiled, parent, cancellationToken)
            : ListChildrenByScan(session, compiled, request, parent, cancellationToken);
        var folderNodes = listing.Folders;
        var fileEntryIds = listing.FileEntryIds;
        var totalChildren = (long)folderNodes.Length + fileEntryIds.Count;
        var pageNodes = new List<ArchiveChildNode>(limit);
        for (long childIndex = offset; childIndex < totalChildren && pageNodes.Count < limit; childIndex++)
        {
            if (childIndex < folderNodes.Length)
            {
                pageNodes.Add(folderNodes[childIndex]);
                continue;
            }
            var entry = session.ReadEntry(fileEntryIds[checked((int)(childIndex - folderNodes.Length))]);
            pageNodes.Add(new ArchiveChildNode(
                $"entry:{entry.EntryId}",
                entry.Name,
                false,
                1,
                entry));
        }
        var consumed = (long)offset + pageNodes.Count;
        cancellationToken.ThrowIfCancellationRequested();
        var nextOffset = consumed < totalChildren ? checked((int)consumed) : (int?)null;
        return new ArchiveChildrenResult(
            session.Id,
            request.QueryId,
            pageNodes,
            nextOffset is not null,
            offset,
            totalChildren,
            nextOffset);
    }

    /// <summary>
    /// The index is sorted by path, so every descendant of a folder occupies one
    /// contiguous run of rows. When the request groups on the entry path and the
    /// query preserves index order, a folder listing is two binary searches and a
    /// walk of that run instead of a pass over the whole archive.
    /// </summary>
    private static bool CanWalkSortedRange(ArchiveChildrenRequest request, CompiledArchiveQuery? compiled) =>
        !request.IncludePackageRoot
        && string.IsNullOrWhiteSpace(request.Category)
        && (compiled is null || compiled.HasAscendingEntryIds);

    private static ChildListing ListChildrenBySortedRange(
        ArchiveSession session,
        CompiledArchiveQuery? compiled,
        string parent,
        CancellationToken cancellationToken)
    {
        var rowCount = compiled?.EntryCount ?? session.Index.EntryCount;
        var low = FindPrefixBoundary(session, compiled, 0, rowCount, parent, after: false);
        var high = FindPrefixBoundary(session, compiled, low, rowCount, parent, after: true);
        var folders = new List<ArchiveChildNode>();
        var files = new List<long>();
        var position = low;
        while (position < high)
        {
            if ((position & 0xFFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
            }
            var path = ReadRowPath(session, compiled, position);
            if (ArchivePathOrder.ComparePrefix(path, parent) != 0)
            {
                // The range came from the index's own ordering, so this is unreachable
                // unless the index is not ordered the way it claims. Skip rather than
                // index off the end of the path and fail the whole listing.
                position++;
                continue;
            }
            var relative = path.AsSpan(parent.Length);
            var separator = relative.IndexOf('/');
            if (separator < 0)
            {
                if (!relative.IsEmpty)
                {
                    files.Add(RowEntryId(compiled, position));
                }
                position++;
                continue;
            }
            var name = relative[..separator].ToString();
            var folderPath = parent + name;
            var blockEnd = FindPrefixBoundary(session, compiled, position + 1, high, folderPath + "/", after: true);
            folders.Add(new ArchiveChildNode(folderPath, name, true, blockEnd - position));
            position = blockEnd;
        }
        cancellationToken.ThrowIfCancellationRequested();
        return new ChildListing([.. folders], files);
    }

    /// <summary>
    /// Returns the first row at or after <paramref name="low"/> that sorts at
    /// (<paramref name="after"/> false) or past (true) the rows carrying
    /// <paramref name="prefix"/>.
    /// </summary>
    private static long FindPrefixBoundary(
        ArchiveSession session,
        CompiledArchiveQuery? compiled,
        long low,
        long high,
        string prefix,
        bool after)
    {
        var target = after ? 1 : 0;
        while (low < high)
        {
            var middle = low + (high - low) / 2;
            if (ArchivePathOrder.ComparePrefix(ReadRowPath(session, compiled, middle), prefix) < target)
            {
                low = middle + 1;
            }
            else
            {
                high = middle;
            }
        }
        return low;
    }

    private static string ReadRowPath(ArchiveSession session, CompiledArchiveQuery? compiled, long row) =>
        session.Index.ReadEntryPath(RowEntryId(compiled, row));

    private static long RowEntryId(CompiledArchiveQuery? compiled, long row) =>
        compiled is null ? row : compiled.EntryIdAt(row);

    /// <summary>
    /// The general listing: a pass over every row in the query. It still avoids
    /// <see cref="ArchiveSession.ReadEntry"/>, because a path is all the grouping
    /// needs and the category and role a filter tests are derived from that path.
    /// </summary>
    private static ChildListing ListChildrenByScan(
        ArchiveSession session,
        CompiledArchiveQuery? compiled,
        ArchiveChildrenRequest request,
        string parent,
        CancellationToken cancellationToken)
    {
        var categoryFilter = CategoryFilter.Parse(request.Category);
        var folders = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
        var entries = new List<(string Path, long EntryId)>();
        var rowCount = compiled?.EntryCount ?? session.Index.EntryCount;
        for (long row = 0; row < rowCount; row++)
        {
            if ((row & 0xFFF) == 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
            }
            var entryId = RowEntryId(compiled, row);
            var path = session.Index.ReadEntryPath(entryId);
            if (!categoryFilter.Matches(path))
            {
                continue;
            }
            var hierarchyPath = request.IncludePackageRoot
                ? StructurePath(session, entryId, path)
                : path;
            if (!hierarchyPath.StartsWith(parent, StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }
            var relative = hierarchyPath[parent.Length..].TrimStart('/');
            if (relative.Length == 0)
            {
                continue;
            }
            var separator = relative.IndexOf('/');
            if (separator >= 0)
            {
                var name = relative[..separator];
                var full = string.IsNullOrEmpty(parent) ? name : $"{parent.TrimEnd('/')}/{name}";
                folders[full] = folders.GetValueOrDefault(full) + 1;
            }
            else
            {
                entries.Add((path, entryId));
            }
        }

        var folderNodes = folders
            .OrderBy(static pair => pair.Key, StringComparer.OrdinalIgnoreCase)
            .Select(static pair => new ArchiveChildNode(pair.Key, Path.GetFileName(pair.Key), true, pair.Value))
            .ToArray();
        entries.Sort(static (left, right) =>
        {
            var compared = StringComparer.OrdinalIgnoreCase.Compare(left.Path, right.Path);
            return compared != 0 ? compared : left.EntryId.CompareTo(right.EntryId);
        });
        return new ChildListing(folderNodes, entries.Select(static item => item.EntryId).ToList());
    }

    private readonly record struct ChildListing(ArchiveChildNode[] Folders, List<long> FileEntryIds);

    /// <summary>
    /// A children request names one facet, which is either an extension category or a
    /// role. Both are derived from the path, so the filter never needs a full entry.
    /// </summary>
    private readonly record struct CategoryFilter(
        bool Active,
        ArchiveExtensionCategory? Category,
        ArchiveEntryRole? Role)
    {
        public static CategoryFilter Parse(string? value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return new CategoryFilter(false, null, null);
            }
            var text = value.Trim();
            return new CategoryFilter(
                true,
                Enum.TryParse<ArchiveExtensionCategory>(text, ignoreCase: true, out var category) ? category : null,
                Enum.TryParse<ArchiveEntryRole>(text, ignoreCase: true, out var role) ? role : null);
        }

        public bool Matches(string path)
        {
            if (!Active)
            {
                return true;
            }
            if (Category is null && Role is null)
            {
                return false;
            }
            var extension = Path.GetExtension(path).ToLowerInvariant();
            return (Category is { } category && ArchiveEntryClassifier.ClassifyExtensionCategory(extension) == category)
                || (Role is { } role && ArchiveEntryClassifier.Classify(path, extension) == role);
        }
    }

    public IReadOnlyList<long> GetEntryIds(string sessionId, string queryId)
    {
        var session = sessions.GetRequired(sessionId);
        return session.GetRequiredQuery(queryId).MaterializeEntryIds();
    }

    private static ArchiveQueryHandle Compile(
        ArchiveSession session,
        ArchiveQuery query,
        long generation,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        var requestedIds = query.EntryIds is { Count: > 0 }
            ? query.EntryIds.Distinct().ToArray()
            : null;
        if (requestedIds is { Length: > MaximumBoundedEntryIds })
        {
            throw new InvalidDataException($"Archive queries may contain at most {MaximumBoundedEntryIds} bounded entry ids.");
        }
        if (CanUseIdentityOrder(query))
        {
            cancellationToken.ThrowIfCancellationRequested();
            var directQueryId = Guid.NewGuid().ToString("N");
            var direct = CompiledArchiveQuery.Identity(
                directQueryId,
                generation,
                query,
                session.Index.EntryCount);
            session.StoreQuery(direct);
            Publish(progress, new ProgressUpdate(direct.EntryCount, direct.EntryCount, "query_direct"));
            return new ArchiveQueryHandle(
                session.Id,
                directQueryId,
                generation,
                direct.EntryCount);
        }
        var candidateIds = requestedIds;
        if (candidateIds is null && query.Extensions is { Count: > 0 })
        {
            var extensions = query.Extensions.Select(NormalizeExtension).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            if (!extensions.Any(static value => value is "*" or ".*" or "all"))
            {
                candidateIds = session.Index.GetEntryIdsByExtension(
                    extensions,
                    cancellationToken,
                    current => Publish(progress, new ProgressUpdate(current, session.Index.EntryCount, "query_extension_index")));
            }
        }
        var total = candidateIds?.LongLength ?? session.Index.EntryCount;
        var filter = QueryFilter.Create(query);
        // The name fields depend only on the file name: read them from the session's
        // column, and only when a text term could match one.
        var hasNames = session.TryGetNameIndex(out var nameIndex);
        var names = hasNames && filter.MayMatchNames(nameIndex!)
            ? session.GetNameColumn(nameIndex!, cancellationToken)
            : null;
        var sortNames = hasNames && query.SortActive &&
            query.SortField is ArchiveSortField.KnownName or ArchiveSortField.ExactName or ArchiveSortField.NameEvidence
            ? names ?? session.GetNameColumn(nameIndex!, cancellationToken)
            : null;
        var candidatePamts = query.SortActive ? new CandidatePamts(session.Index) : null;
        Publish(progress, new ProgressUpdate(0, total, "query_scan"));
        var chunkCount = ArchiveParallel.ChunkCount(total);
        var chunkIds = query.SortActive ? null : new List<long>?[chunkCount];
        var chunkCandidates = query.SortActive ? new List<QueryCandidate>?[chunkCount] : null;
        var progressGate = new object();
        long scanned = 0;
        ArchiveParallel.ForEachChunk(total, cancellationToken, (chunk, start, end) =>
        {
            var ids = chunkIds is null ? null : new List<long>();
            var candidates = chunkCandidates is null ? null : new List<QueryCandidate>();
            for (var candidateIndex = start; candidateIndex < end; candidateIndex++)
            {
                if ((candidateIndex & 0xFFF) == 0)
                {
                    cancellationToken.ThrowIfCancellationRequested();
                }
                var entryId = candidateIds is null ? candidateIndex : candidateIds[candidateIndex];
                if (entryId < 0 || entryId >= session.Index.EntryCount)
                {
                    continue;
                }
                if (!filter.Matches(session.Index, entryId, names))
                {
                    continue;
                }
                if (candidates is not null)
                {
                    candidates.Add(QueryCandidate.Create(
                        session.Index,
                        entryId,
                        query.SortField,
                        sortNames?[entryId],
                        candidatePamts!));
                }
                else
                {
                    ids!.Add(entryId);
                }
            }
            if (chunkIds is not null)
            {
                chunkIds[chunk] = ids;
            }
            else
            {
                chunkCandidates![chunk] = candidates;
            }
            lock (progressGate)
            {
                scanned += end - start;
                Publish(progress, new ProgressUpdate(scanned, total, "query_scan"));
            }
        });

        cancellationToken.ThrowIfCancellationRequested();
        long[] ids;
        if (chunkCandidates is not null)
        {
            // Ties fall back on the entry id, so this is a total order and the
            // parallel merge produces exactly the sequential sort's order.
            var candidates = ArchiveParallel.SortedConcat(
                chunkCandidates,
                (left, right) => CompareCandidates(left, right, query.SortField, query.SortDescending),
                cancellationToken);
            ids = candidates.Select(static item => item.EntryId).ToArray();
        }
        else
        {
            ids = ArchiveParallel.Concat(chunkIds!);
        }
        var queryId = Guid.NewGuid().ToString("N");
        session.StoreQuery(CompiledArchiveQuery.Materialized(queryId, generation, query, ids));
        Publish(progress, new ProgressUpdate(total, total, "query_complete"));
        return new ArchiveQueryHandle(session.Id, queryId, generation, ids.LongLength);
    }

    private static bool CanUseIdentityOrder(ArchiveQuery query) =>
        query.EntryIds is not { Count: > 0 }
        && !query.SortActive
        && string.IsNullOrWhiteSpace(query.IncludeText)
        && string.IsNullOrWhiteSpace(query.ExcludeText)
        && query.Extensions is not { Count: > 0 }
        && query.Packages is not { Count: > 0 }
        && string.IsNullOrWhiteSpace(query.Folder)
        && query.Roles is not { Count: > 0 }
        && query.TechnicalSuffixes is not { Count: > 0 }
        && query.MinimumSize is not > 0
        && !query.PreviewableOnly
        && !query.ActiveOverridesOnly;

    private static bool MatchesExtension(string extension, string candidate)
    {
        var normalized = NormalizeExtension(candidate);
        if (normalized is "*" or ".*" or "all")
        {
            return true;
        }
        return extension.Equals(normalized, StringComparison.OrdinalIgnoreCase);
    }

    private static string NormalizeExtension(string candidate)
    {
        var normalized = candidate.Trim().ToLowerInvariant();
        return normalized is "*" or ".*" or "all" || normalized.StartsWith('.')
            ? normalized
            : "." + normalized;
    }

    private static int CompareCandidates(
        QueryCandidate left,
        QueryCandidate right,
        ArchiveSortField field,
        bool descending)
    {
        var result = CompareCandidateValues(left, right, field);
        if (result != 0)
        {
            return descending ? -result : result;
        }
        return left.EntryId.CompareTo(right.EntryId);
    }

    private static int CompareCandidateValues(QueryCandidate left, QueryCandidate right, ArchiveSortField field)
    {
        var result = field switch
        {
            ArchiveSortField.OriginalSize or ArchiveSortField.StoredSize =>
                CompareNumbers(left.PrimaryNumber, right.PrimaryNumber, left.SecondaryNumber, right.SecondaryNumber),
            ArchiveSortField.Compression =>
                CompareCompression(left, right),
            _ => CompareNatural(left.PrimaryText, right.PrimaryText),
        };
        if (result != 0) return result;
        result = CompareNatural(left.Path, right.Path);
        if (result != 0) return result;
        result = CompareNatural(left.Package, right.Package);
        if (result != 0) return result;
        result = left.PazIndex.CompareTo(right.PazIndex);
        if (result != 0) return result;
        result = left.ArchiveOffset.CompareTo(right.ArchiveOffset);
        if (result != 0) return result;
        result = left.OriginalSize.CompareTo(right.OriginalSize);
        if (result != 0) return result;
        return left.StoredSize.CompareTo(right.StoredSize);
    }

    private static int CompareNumbers(long left, long right, long leftSecondary, long rightSecondary)
    {
        var result = left.CompareTo(right);
        return result != 0 ? result : leftSecondary.CompareTo(rightSecondary);
    }

    private static int CompareCompression(QueryCandidate left, QueryCandidate right)
    {
        var result = CompareNatural(left.PrimaryText, right.PrimaryText);
        if (result != 0) return result;
        result = left.PrimaryNumber.CompareTo(right.PrimaryNumber);
        return result != 0 ? result : left.SecondaryNumber.CompareTo(right.SecondaryNumber);
    }

    private static int CompareNatural(string left, string right)
    {
        var leftIndex = 0;
        var rightIndex = 0;
        while (leftIndex < left.Length && rightIndex < right.Length)
        {
            var leftDigit = char.IsDigit(left[leftIndex]);
            var rightDigit = char.IsDigit(right[rightIndex]);
            if (leftDigit != rightDigit)
            {
                return leftDigit ? -1 : 1;
            }
            var leftEnd = leftIndex + 1;
            while (leftEnd < left.Length && char.IsDigit(left[leftEnd]) == leftDigit) leftEnd++;
            var rightEnd = rightIndex + 1;
            while (rightEnd < right.Length && char.IsDigit(right[rightEnd]) == rightDigit) rightEnd++;
            int result;
            if (leftDigit)
            {
                var leftSignificant = leftIndex;
                while (leftSignificant < leftEnd - 1 && left[leftSignificant] == '0') leftSignificant++;
                var rightSignificant = rightIndex;
                while (rightSignificant < rightEnd - 1 && right[rightSignificant] == '0') rightSignificant++;
                result = (leftEnd - leftSignificant).CompareTo(rightEnd - rightSignificant);
                if (result == 0)
                {
                    result = left.AsSpan(leftSignificant, leftEnd - leftSignificant)
                        .SequenceCompareTo(right.AsSpan(rightSignificant, rightEnd - rightSignificant));
                }
                if (result == 0)
                {
                    result = left.AsSpan(leftIndex, leftEnd - leftIndex)
                        .SequenceCompareTo(right.AsSpan(rightIndex, rightEnd - rightIndex));
                }
            }
            else
            {
                result = left.AsSpan(leftIndex, leftEnd - leftIndex)
                    .SequenceCompareTo(right.AsSpan(rightIndex, rightEnd - rightIndex));
            }
            if (result != 0) return result;
            leftIndex = leftEnd;
            rightIndex = rightEnd;
        }
        return (left.Length - leftIndex).CompareTo(right.Length - rightIndex);
    }

    private static string NaturalText(string? value) =>
        (value ?? string.Empty).Replace('\\', '/').Trim().ToLowerInvariant();

    private static string CompressionLabel(int compressionType) => compressionType switch
    {
        0 => "None",
        1 => "Partial",
        2 => "LZ4",
        3 => "Zlib",
        4 => "QuickLZ",
        _ => compressionType.ToString(System.Globalization.CultureInfo.InvariantCulture),
    };

    private static readonly HashSet<string> BrowserImageExtensions = new(StringComparer.Ordinal)
    {
        ".bmp", ".dds", ".gif", ".hdr", ".jpeg", ".jpg", ".png", ".tga", ".tif", ".tiff", ".webp",
    };

    private static readonly HashSet<string> BrowserAudioExtensions = new(StringComparer.Ordinal)
    {
        ".mp3", ".ogg", ".wem", ".wav",
    };

    private static readonly HashSet<string> BrowserVideoExtensions = new(StringComparer.Ordinal)
    {
        ".bk2", ".mp4",
    };

    private static readonly HashSet<string> BrowserTextExtensions = new(StringComparer.Ordinal)
    {
        ".bnk", ".cfg", ".css", ".csv", ".dae", ".html", ".gltf", ".h", ".hpp", ".ini", ".json",
        ".log", ".lua", ".material", ".mtl", ".obj", ".paloc", ".app_xml", ".pami", ".pac_xml",
        ".pam_xml", ".pamlod_xml", ".prefabdata_xml", ".shader", ".thtml", ".txt", ".xml", ".yaml", ".yml",
    };

    private static readonly HashSet<string> BrowserAnimationExtensions = new(StringComparer.Ordinal)
    {
        ".paa", ".motionblending", ".pae", ".paem", ".papr", ".paseq", ".paseqc", ".paschedule",
        ".paschedulepath", ".pastage",
    };

    private static readonly HashSet<string> BrowserModelExtensions = new(StringComparer.Ordinal)
    {
        ".pac", ".pam", ".pamlod", ".obj", ".fbx", ".dae", ".gltf", ".glb", ".mesh", ".mdl", ".model",
        ".pat", ".patx",
    };

    private static string RoleDisplayText(ArchiveEntryDto entry)
    {
        var extension = entry.Extension.ToLowerInvariant();
        var path = entry.Path.Replace('\\', '/').ToLowerInvariant();
        var basename = path[(path.LastIndexOf('/') + 1)..];
        string role;
        if (BrowserImageExtensions.Contains(extension))
        {
            role = "Texture";
        }
        else if (extension is ".pami" or ".pac_xml" or ".pam_xml" or ".pamlod_xml" ||
                 extension == ".xml" &&
                 (basename.EndsWith(".pac.xml", StringComparison.Ordinal) ||
                  basename.EndsWith(".pam.xml", StringComparison.Ordinal) ||
                  basename.EndsWith(".pamlod.xml", StringComparison.Ordinal)))
        {
            role = "Material";
        }
        else if (extension is ".hkx" or ".hkt")
        {
            role = path.Contains("meshphysics", StringComparison.Ordinal) ||
                path.Contains("havokphysics", StringComparison.Ordinal) ||
                path.Contains("ragdoll", StringComparison.Ordinal) ||
                path.Contains("physics", StringComparison.Ordinal) ? "Physics" : "HKX";
        }
        else if (extension == ".paa_metabin")
        {
            role = "Animation Metadata";
        }
        else if (BrowserAnimationExtensions.Contains(extension))
        {
            role = "Animation";
        }
        else if (extension == ".pab")
        {
            role = "Skeleton / Rig";
        }
        else if (extension is ".prefab" or ".prefabdata_xml" or ".prefabdata.xml" or ".pappt")
        {
            role = "Prefab";
        }
        else if (extension == ".pamhc")
        {
            role = "Model Property Metadata";
        }
        else if (extension == ".paccd")
        {
            role = "Character Customization";
        }
        else if (extension == ".seqmt")
        {
            role = "Sequence Texture Metadata";
        }
        else if (BrowserAudioExtensions.Contains(extension))
        {
            role = "Audio";
        }
        else if (BrowserVideoExtensions.Contains(extension))
        {
            role = "Video";
        }
        else if (BrowserTextExtensions.Contains(extension) ||
                 extension is ".meshinfo" or ".motionblending" or ".paa_metabin" or ".prefab" or ".pappt" or ".pamhc" or ".paccd" or ".seqmt")
        {
            role = IsUiPath(path) ? "UI" : "Metadata";
        }
        else if (BrowserModelExtensions.Contains(extension))
        {
            role = "Mesh";
        }
        else
        {
            role = IsUiPath(path) ? "UI" : "Unknown";
        }
        return $"{role} {extension}".Trim();
    }

    private static bool IsUiPath(string normalizedPath) =>
        normalizedPath.Contains("/ui", StringComparison.Ordinal) || normalizedPath.StartsWith("ui/", StringComparison.Ordinal);

    private static string NormalizeFolder(string? value)
    {
        if (string.IsNullOrWhiteSpace(value))
        {
            return string.Empty;
        }
        return value.Replace('\\', '/').Trim('/') + "/";
    }

    private static string StructurePath(ArchiveSession session, long entryId, string path) =>
        StructurePath(session.Index.ReadString(session.Index.GetPamtPathRange(entryId)), path);

    private static string StructurePath(string sourcePamt, string path) =>
        $"{ArchiveEntryClassifier.PackageFolder(sourcePamt).Trim('/')}/{path.Trim('/')}";

    private static void Publish(Func<ProgressUpdate, Task>? progress, ProgressUpdate update) =>
        progress?.Invoke(update).GetAwaiter().GetResult();

    private sealed record QueryCandidate(
        long EntryId,
        string PrimaryText,
        long PrimaryNumber,
        long SecondaryNumber,
        string Path,
        string Package,
        int PazIndex,
        long ArchiveOffset,
        long OriginalSize,
        long StoredSize)
    {
        /// <summary>
        /// Builds the sort key from the index fields. Each value is the one the matching
        /// <see cref="ArchiveEntryDto"/> property of an enriched entry holds (named in the
        /// comments), derived the same way, so a sorted query no longer reads whole entries.
        /// </summary>
        public static QueryCandidate Create(
            ArchiveIndex index,
            long entryId,
            ArchiveSortField field,
            ArchiveEntryNames? names,
            CandidatePamts pamts)
        {
            var facts = index.ReadSortFacts(entryId);
            var pamt = pamts.Get(facts.PamtRange);
            var compressionType = facts.Flags & 0x0F;
            var (text, number, secondary) = field switch
            {
                // Name: the file name of the normalized path.
                ArchiveSortField.Name => (System.IO.Path.GetFileName(facts.Path.Replace('/', System.IO.Path.DirectorySeparatorChar)), 0L, 0L),
                // ItemName: ExactName, else KnownName, else NameEvidence.
                ArchiveSortField.KnownName => (ItemName(names), 0L, 0L),
                ArchiveSortField.ExactName => (names?.ExactName ?? string.Empty, 0L, 0L),
                ArchiveSortField.NameEvidence => (names?.NameEvidence ?? string.Empty, 0L, 0L),
                ArchiveSortField.Extension => (Extension(facts.Path), 0L, 0L),
                ArchiveSortField.Package => (pamt.Package, 0L, 0L),
                ArchiveSortField.OriginalSize => (string.Empty, facts.OriginalSize, facts.StoredSize),
                ArchiveSortField.StoredSize => (string.Empty, facts.StoredSize, facts.OriginalSize),
                // CompressionType is the low flag nibble.
                ArchiveSortField.Compression => (CompressionLabel(compressionType), compressionType, facts.Flags),
                ArchiveSortField.Role => (ArchiveRoleDisplay.For(facts.Path, Extension(facts.Path)), 0L, 0L),
                ArchiveSortField.Category => (ArchiveEntryClassifier.ClassifyExtensionCategory(Extension(facts.Path)).ToString(), 0L, 0L),
                ArchiveSortField.ActiveOverride => (ArchiveIndex.OverrideState(facts.OverrideMetadata, pamt.SourcePamt), 0L, 0L),
                _ => (facts.Path, 0L, 0L),
            };
            // NaturalText is a pure function of its text, so a path key is computed once.
            var naturalPath = NaturalText(facts.Path);
            return new QueryCandidate(
                entryId,
                ReferenceEquals(text, facts.Path) ? naturalPath : NaturalText(text),
                number,
                secondary,
                naturalPath,
                pamt.NaturalPackage,
                facts.PazIndex,
                facts.ArchiveOffset,
                facts.OriginalSize,
                facts.StoredSize);
        }

        private static string Extension(string path) => System.IO.Path.GetExtension(path).ToLowerInvariant();

        private static string ItemName(ArchiveEntryNames? names)
        {
            var exactName = names?.ExactName ?? string.Empty;
            var knownName = names?.KnownName ?? string.Empty;
            return !string.IsNullOrWhiteSpace(exactName)
                ? exactName
                : !string.IsNullOrWhiteSpace(knownName)
                    ? knownName
                    : names?.NameEvidence ?? string.Empty;
        }
    }

    /// <summary>The PAMT path and package label sort keys need, read once per PAMT.</summary>
    private sealed class CandidatePamts(ArchiveIndex index)
    {
        private readonly System.Collections.Concurrent.ConcurrentDictionary<ArchiveIndexStringRange, CandidatePamt> _pamts = new();

        public CandidatePamt Get(ArchiveIndexStringRange range) => _pamts.GetOrAdd(range, value =>
        {
            var sourcePamt = index.ReadString(value);
            var package = ArchiveEntryClassifier.PackageLabel(sourcePamt);
            return new CandidatePamt(sourcePamt, package, NaturalText(package));
        });
    }

    private sealed record CandidatePamt(string SourcePamt, string Package, string NaturalPackage);
}
