using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using Cdmw.FullArchive.Contracts;

namespace Cdmw.FullArchive.Core;

public static class ArchiveFingerprint
{
    // Part of every generation's identity: raise it when the index CDMW derives from
    // unchanged game files changes, so a CDMW update cannot reuse a stale generation.
    // 2: a DLC's copy of a base file outranks the base copy (override flags).
    internal const int IndexDerivation = 2;

    public static Task<ArchiveFingerprintResult> ComputeAsync(
        string packageRoot,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null,
        IReadOnlyList<string>? ignoredFolders = null,
        bool useDefaultIgnoredFolders = true) =>
        ComputeAsync(packageRoot, cancellationToken, progress, ignoredFolders, useDefaultIgnoredFolders, IndexDerivation);

    internal static async Task<ArchiveFingerprintResult> ComputeAsync(
        string packageRoot,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress,
        IReadOnlyList<string>? ignoredFolders,
        bool useDefaultIgnoredFolders,
        int indexDerivation)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(packageRoot);
        var root = Path.GetFullPath(packageRoot);
        if (!File.Exists(root) && !Directory.Exists(root))
        {
            throw new DirectoryNotFoundException($"Archive root does not exist: {root}");
        }

        var files = DiscoverSourceFiles(root, ignoredFolders, useDefaultIgnoredFolders);
        if (!files.Any(static path => path.EndsWith(".pamt", StringComparison.OrdinalIgnoreCase)))
        {
            throw new InvalidDataException("No PAMT files were found under the selected archive root.");
        }

        var contentBytes = files
            .Where(RequiresContentHash)
            .Select(static path => new FileInfo(path).Length)
            .Aggregate(0L, static (total, length) =>
                total > long.MaxValue - length ? long.MaxValue : total + length);
        await PublishProgressAsync(
            progress,
            new ProgressUpdate(0, contentBytes, "fingerprint", RelativeIdentity(root, files[0]))).ConfigureAwait(false);

        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        AppendText(hash, $"cdmw-index-derivation:{indexDerivation}\0");
        var buffer = new byte[128 * 1024];
        var metadata = new byte[16];
        long completedBytes = 0;
        long lastPublishedBytes = 0;
        foreach (var file in files)
        {
            cancellationToken.ThrowIfCancellationRequested();
            var info = new FileInfo(file);
            var relativeIdentity = RelativeIdentity(root, file);
            AppendText(hash, relativeIdentity);
            BinaryPrimitives.WriteInt64LittleEndian(metadata, info.Length);
            BinaryPrimitives.WriteInt64LittleEndian(metadata.AsSpan(8), info.LastWriteTimeUtc.Ticks);
            hash.AppendData(metadata);
            if (RequiresContentHash(file))
            {
                await using var stream = new FileStream(
                    file,
                    FileMode.Open,
                    FileAccess.Read,
                    FileShare.ReadWrite | FileShare.Delete,
                    buffer.Length,
                    FileOptions.Asynchronous | FileOptions.SequentialScan);
                while (true)
                {
                    var read = await stream.ReadAsync(buffer, cancellationToken).ConfigureAwait(false);
                    if (read == 0) break;
                    hash.AppendData(buffer.AsSpan(0, read));
                    completedBytes += read;
                    if (completedBytes - lastPublishedBytes >= 8L * 1024L * 1024L)
                    {
                        lastPublishedBytes = completedBytes;
                        await PublishProgressAsync(
                            progress,
                            new ProgressUpdate(completedBytes, contentBytes, "fingerprint", relativeIdentity)).ConfigureAwait(false);
                    }
                }
            }
        }
        await PublishProgressAsync(
            progress,
            new ProgressUpdate(contentBytes, contentBytes, "fingerprint", "complete")).ConfigureAwait(false);
        return new ArchiveFingerprintResult(Convert.ToHexString(hash.GetHashAndReset()).ToLowerInvariant(), files);
    }

    private static bool RequiresContentHash(string path) =>
        path.EndsWith(".pamt", StringComparison.OrdinalIgnoreCase) ||
        path.EndsWith(".pathc", StringComparison.OrdinalIgnoreCase);

    private static Task PublishProgressAsync(
        Func<ProgressUpdate, Task>? progress,
        ProgressUpdate update) => progress is null ? Task.CompletedTask : progress(update);

    public static IReadOnlyList<string> DiscoverSourceFiles(
        string root, IReadOnlyList<string>? ignoredFolders = null, bool useDefaultIgnoredFolders = true)
    {
        if (File.Exists(root))
        {
            if (!root.EndsWith(".pamt", StringComparison.OrdinalIgnoreCase))
            {
                return [root];
            }
            var packageDirectory = Path.GetDirectoryName(root)
                ?? throw new InvalidDataException("PAMT file has no package directory.");
            var related = Directory.EnumerateFiles(packageDirectory, "*", SearchOption.TopDirectoryOnly)
                .Where(static path =>
                    path.EndsWith(".paz", StringComparison.OrdinalIgnoreCase) ||
                    path.EndsWith(".pathc", StringComparison.OrdinalIgnoreCase))
                .Append(root)
                .ToList();
            var metadataDirectory = Path.Combine(Path.GetDirectoryName(packageDirectory) ?? packageDirectory, "meta");
            if (Directory.Exists(metadataDirectory))
            {
                related.AddRange(Directory.EnumerateFiles(metadataDirectory, "*.pathc", SearchOption.TopDirectoryOnly));
            }
            return related.Distinct(StringComparer.OrdinalIgnoreCase).Order(StringComparer.OrdinalIgnoreCase).ToArray();
        }
        var topLevelOptions = new EnumerationOptions
        {
            IgnoreInaccessible = true,
            AttributesToSkip = FileAttributes.ReparsePoint,
            MatchCasing = MatchCasing.CaseInsensitive,
        };
        var ignored = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var value in ignoredFolders ?? [])
        {
            var path = (value ?? "").Trim().Replace('\\', '/').TrimEnd('/');
            if (path.Length == 0 || path.Split('/').Any(static part => part is "" or "." or "..")
                || path.Any(static character => character < 32 || "<>:\"|?*".Contains(character)))
                throw new ArgumentException("Ignored folders must be relative folder paths without wildcards or '..'.");
            ignored.Add(path);
        }
        var files = new List<string>();
        var pending = new Stack<string>();
        pending.Push(root);
        while (pending.TryPop(out var directory))
        {
            files.AddRange(Directory.EnumerateFiles(directory, "*", topLevelOptions).Where(static path =>
                path.EndsWith(".pamt", StringComparison.OrdinalIgnoreCase)
                || path.EndsWith(".paz", StringComparison.OrdinalIgnoreCase)
                || path.EndsWith(".pathc", StringComparison.OrdinalIgnoreCase)));
            foreach (var child in Directory.EnumerateDirectories(directory, "*", topLevelOptions))
            {
                var relative = Path.GetRelativePath(root, child).Replace('\\', '/');
                if (useDefaultIgnoredFolders && IsIgnoredArchiveDirectory(relative)) continue;
                if (ignored.Contains(relative)) continue;
                pending.Push(child);
            }
        }
        return files.Order(StringComparer.OrdinalIgnoreCase).ToArray();
    }

    private static bool IsIgnoredArchiveDirectory(string relativePath)
    {
        return relativePath.Equals("cdmods", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("backups", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("crimsonforge_backups", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("dmmsa", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("dmmgen", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("CrimsonFastLoad.backup", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals(".cdmw", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals(".CrimsonModsCache", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("bin64", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("BSX", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("CDAL", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("CrimsonFastLoad", StringComparison.OrdinalIgnoreCase)
            || relativePath.Equals("dmm", StringComparison.OrdinalIgnoreCase);
    }

    private static string RelativeIdentity(string root, string file) =>
        File.Exists(root)
            ? Path.GetRelativePath(Path.GetDirectoryName(root)!, file).Replace('\\', '/').ToLowerInvariant()
            : Path.GetRelativePath(root, file).Replace('\\', '/').ToLowerInvariant();

    private static void AppendText(IncrementalHash hash, string value) => hash.AppendData(Encoding.UTF8.GetBytes(value));
}

public sealed record ArchiveFingerprintResult(string Value, IReadOnlyList<string> SourceFiles);
