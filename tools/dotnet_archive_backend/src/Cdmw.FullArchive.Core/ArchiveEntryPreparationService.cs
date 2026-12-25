using System.Buffers;
using System.Runtime.ExceptionServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Cdmw.FullArchive.Contracts;

namespace Cdmw.FullArchive.Core;

public sealed class ArchiveEntryPreparationService(
    ArchiveSessionManager sessions,
    NativeArchiveCore native)
{
    public const int MaximumBatchEntries = 4096;
    private const int PreparedMetadataSchema = 1;
    private const int HashBufferSize = 128 * 1024;
    private const int HashProgressIntervalBytes = 8 * 1024 * 1024;
    private readonly ArchiveContentArtifactService _contentArtifacts = new();
    // Fixed stripes bound memory while coordinating identical prepared paths,
    // including requests from separate sessions/services in this worker.
    private static readonly SemaphoreSlim[] PreparationGates =
        Enumerable.Range(0, 256).Select(_ => new SemaphoreSlim(1, 1)).ToArray();

    public async Task<PrepareEntryResult> PrepareAsync(
        PrepareEntryRequest request,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        ArgumentNullException.ThrowIfNull(request);
        var session = sessions.GetRequired(request.SessionId);
        var entry = session.ReadEntry(request.EntryId);
        var sourceSha256 = await HashArchiveRangeAsync(entry, cancellationToken, progress).ConfigureAwait(false);
        var identityText = $"{session.Fingerprint}\n{entry.Identity.NormalizedPath}\n{entry.Identity.SourcePamt}\n{entry.PazIndex}\n{entry.Offset}\n{sourceSha256}";
        // Do not reuse PartialRaw static geometry prepared by older decoders.
        // A new path also keeps existing consumers' leased bytes immutable.
        if (entry.Extension is ".pam" or ".pamlod") identityText += "\nstatic-mesh-v2";
        var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(identityText))).ToLowerInvariant();
        var gate = PreparationGates[Convert.ToByte(key[..2], 16)];
        await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
        try
        {
            return await PrepareCachedAsync(request, session, entry, key, sourceSha256, cancellationToken, progress)
                .ConfigureAwait(false);
        }
        finally
        {
            gate.Release();
        }
    }

    private async Task<PrepareEntryResult> PrepareCachedAsync(
        PrepareEntryRequest request,
        ArchiveSession session,
        ArchiveEntryDto entry,
        string key,
        string sourceSha256,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        // Check again after earlier requests have published their complete file,
        // metadata and optional analysis; only one request decodes shared inputs.
        var preparedRoot = Path.Combine(session.GenerationPath, "p", key[..2]);
        var extension = entry.Extension.Length <= 16 ? entry.Extension : string.Empty;
        var destination = Path.Combine(preparedRoot, key + extension);
        var legacy = Path.Combine(session.GenerationPath, "prepared", key[..2], key + extension);
        if (!File.Exists(destination) && File.Exists(legacy))
        {
            destination = legacy;
            preparedRoot = Path.GetDirectoryName(legacy)!;
        }
        GameFolderPolicy.RejectLinks(Path.GetDirectoryName(preparedRoot)!, preparedRoot);
        Directory.CreateDirectory(preparedRoot);
        if (File.Exists(destination))
        {
            var info = new FileInfo(destination);
            var metadata = await ReadPreparedMetadataAsync(destination, cancellationToken).ConfigureAwait(false);
            if (MetadataMatches(metadata, info, sourceSha256))
            {
                var analysis = await BuildAnalysisFromFileIfRequestedAsync(
                    request,
                    entry,
                    destination,
                    cancellationToken).ConfigureAwait(false);
                return Result(
                    session,
                    entry,
                    destination,
                    info.Length,
                    metadata!.PreparedSha256,
                    "prepared cache hit",
                    analysis);
            }
            if (metadata is null)
            {
                var existingHash = await HashFileAsync(destination, cancellationToken).ConfigureAwait(false);
                await WritePreparedMetadataAsync(
                    destination,
                    sourceSha256,
                    existingHash,
                    info,
                    cancellationToken).ConfigureAwait(false);
                var analysis = await BuildAnalysisFromFileIfRequestedAsync(
                    request,
                    entry,
                    destination,
                    cancellationToken).ConfigureAwait(false);
                return Result(session, entry, destination, info.Length, existingHash, "prepared cache hit", analysis);
            }
            TryDelete(destination);
            TryDelete(MetadataPath(destination));
        }

        if (progress is not null)
        {
            await progress(new ProgressUpdate(0, entry.OriginalSize, "prepare_decode", entry.Path)).ConfigureAwait(false);
        }
        var decoded = await Task.Run(() => native.Decode(entry), cancellationToken).ConfigureAwait(false);
        var preparedSha256 = Convert.ToHexString(SHA256.HashData(decoded.Bytes)).ToLowerInvariant();
        cancellationToken.ThrowIfCancellationRequested();
        var staging = Path.Combine(preparedRoot, $".{Guid.NewGuid():N}.tmp");
        try
        {
            await using (var stream = new FileStream(
                staging,
                FileMode.CreateNew,
                FileAccess.Write,
                FileShare.None,
                128 * 1024,
                FileOptions.Asynchronous | FileOptions.WriteThrough))
            {
                await stream.WriteAsync(decoded.Bytes, cancellationToken).ConfigureAwait(false);
                await stream.FlushAsync(cancellationToken).ConfigureAwait(false);
                stream.Flush(flushToDisk: true);
            }
            cancellationToken.ThrowIfCancellationRequested();
            try
            {
                File.Move(staging, destination);
            }
            catch (IOException) when (File.Exists(destination))
            {
                var publishedHash = await HashFileAsync(destination, cancellationToken).ConfigureAwait(false);
                if (!string.Equals(publishedHash, preparedSha256, StringComparison.OrdinalIgnoreCase))
                {
                    throw new InvalidDataException("Concurrent prepared cache publication produced different bytes.");
                }
            }
            var info = new FileInfo(destination);
            await WritePreparedMetadataAsync(
                destination,
                sourceSha256,
                preparedSha256,
                info,
                cancellationToken).ConfigureAwait(false);
            if (progress is not null)
            {
                await progress(new ProgressUpdate(decoded.Bytes.LongLength, decoded.Bytes.LongLength, "prepare_complete", entry.Path)).ConfigureAwait(false);
            }
            var analysis = request.IncludeContentAnalysis
                ? await _contentArtifacts.BuildFromBytesAsync(
                    destination,
                    entry.Extension,
                    entry.Path,
                    decoded.Bytes,
                    cancellationToken).ConfigureAwait(false)
                : null;
            sessions.RequestCacheMaintenance();
            return Result(session, entry, destination, info.Length, preparedSha256, decoded.Note, analysis);
        }
        finally
        {
            TryDelete(staging);
        }
    }

    public async Task<PrepareEntriesResult> PrepareManyAsync(
        PrepareEntriesRequest request,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress = null)
    {
        ArgumentNullException.ThrowIfNull(request);
        if (request.EntryIds.Count is < 1 or > MaximumBatchEntries)
        {
            throw new InvalidDataException(
                $"Prepare entry batches require between 1 and {MaximumBatchEntries:N0} entry ids.");
        }
        if (request.EntryIds.Any(static entryId => entryId < 0) ||
            request.EntryIds.Distinct().Count() != request.EntryIds.Count)
        {
            throw new InvalidDataException("Prepare entry batches require unique non-negative entry ids.");
        }
        if (request.ContentAnalysisEntryId is { } analysisEntryId && !request.EntryIds.Contains(analysisEntryId))
        {
            throw new InvalidDataException("The content-analysis entry id must be included in the prepare batch.");
        }

        // Preparation is per-entry hashing, decoding, and file publication with
        // no cross-entry state; identical destinations share their preparation
        // gate while distinct entries run with bounded parallelism.
        // Results keep request order because the shell
        // asserts it, and the first failure fails the whole batch, naming the file,
        // unless the caller goes on without files that cannot be read.
        var entryIds = request.EntryIds;
        var results = new PrepareEntryResult?[entryIds.Count];
        var unreadable = new UnreadableEntry?[entryIds.Count];
        Exception? firstFailure = null;
        using var failureCancellation = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        try
        {
            await Parallel.ForEachAsync(
                Enumerable.Range(0, entryIds.Count),
                new ParallelOptions
                {
                    MaxDegreeOfParallelism = Math.Clamp(Environment.ProcessorCount, 1, 8),
                    CancellationToken = failureCancellation.Token,
                },
                async (index, token) =>
                {
                    var entryId = entryIds[index];
                    try
                    {
                        results[index] = await PrepareAsync(
                            new PrepareEntryRequest(
                                request.SessionId,
                                entryId,
                                IncludeContentAnalysis: request.ContentAnalysisEntryId == entryId),
                            token,
                            progress).ConfigureAwait(false);
                    }
                    catch (OperationCanceledException) when (token.IsCancellationRequested)
                    {
                        throw;
                    }
                    catch (Exception exception) when (request.AllowUnreadable && IsUnreadable(exception))
                    {
                        var path = sessions.GetRequired(request.SessionId).Index.ReadEntryPath(entryId);
                        unreadable[index] = new UnreadableEntry(entryId, path, exception.Message);
                    }
                    catch (Exception exception)
                    {
                        Interlocked.CompareExchange(ref firstFailure, NamingFile(request.SessionId, entryId, exception), null);
                        failureCancellation.Cancel();
                        throw;
                    }
                }).ConfigureAwait(false);
        }
        catch (Exception) when (firstFailure is not null && !cancellationToken.IsCancellationRequested)
        {
            ExceptionDispatchInfo.Capture(firstFailure).Throw();
            throw;
        }
        cancellationToken.ThrowIfCancellationRequested();
        var prepared = results.OfType<PrepareEntryResult>().ToArray();
        long totalBytes = 0;
        foreach (var item in prepared)
        {
            totalBytes = checked(totalBytes + item.Size);
        }
        return new PrepareEntriesResult(
            request.SessionId,
            prepared,
            entryIds.Count,
            prepared.Length,
            totalBytes,
            request.AllowUnreadable ? unreadable.OfType<UnreadableEntry>().ToArray() : null);
    }

    /// <summary>The file's own bytes are at fault: damaged, cut short, or in a form the game does not use.</summary>
    private static bool IsUnreadable(Exception exception) =>
        exception is InvalidDataException or NativeArchiveException or EndOfStreamException;

    /// <summary>The same failure, saying which file of the batch it is about.</summary>
    private Exception NamingFile(string sessionId, long entryId, Exception exception)
    {
        if (!IsUnreadable(exception))
        {
            return exception;
        }
        var path = sessions.GetRequired(sessionId).Index.ReadEntryPath(entryId);
        return exception is NativeArchiveException native
            ? new NativeArchiveException(native.Status, $"{path}: {native.Message}", native.SourcePath)
            : new InvalidDataException($"{path}: {exception.Message}", exception);
    }

    private static PrepareEntryResult Result(
        ArchiveSession session,
        ArchiveEntryDto entry,
        string path,
        long size,
        string hash,
        string? note,
        ArchiveContentArtifact? analysis = null) => new(
        new ArchiveEntryRef(session.Id, entry.EntryId, entry.Identity, entry.Path),
        path,
        size,
        hash,
        note,
        analysis?.JsonPath,
        analysis?.TextPath,
        analysis?.Version);

    private async Task<ArchiveContentArtifact?> BuildAnalysisFromFileIfRequestedAsync(
        PrepareEntryRequest request,
        ArchiveEntryDto entry,
        string preparedPath,
        CancellationToken cancellationToken)
    {
        if (!request.IncludeContentAnalysis) return null;
        return await _contentArtifacts.BuildFromFileAsync(
            preparedPath,
            entry.Extension,
            entry.Path,
            cancellationToken).ConfigureAwait(false);
    }

    private static async Task<string> HashFileAsync(string path, CancellationToken cancellationToken)
    {
        await using var stream = new FileStream(
            path,
            FileMode.Open,
            FileAccess.Read,
            FileShare.ReadWrite | FileShare.Delete,
            128 * 1024,
            FileOptions.Asynchronous | FileOptions.SequentialScan);
        var hash = await SHA256.HashDataAsync(stream, cancellationToken).ConfigureAwait(false);
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    private static async Task<string> HashArchiveRangeAsync(
        ArchiveEntryDto entry,
        CancellationToken cancellationToken,
        Func<ProgressUpdate, Task>? progress)
    {
        if (entry.Offset < 0 || entry.StoredSize < 0)
        {
            throw new InvalidDataException("Archive entry has a negative source range.");
        }
        await using var stream = new FileStream(
            entry.PazFile,
            FileMode.Open,
            FileAccess.Read,
            FileShare.ReadWrite | FileShare.Delete,
            HashBufferSize,
            FileOptions.Asynchronous | FileOptions.RandomAccess);
        if (entry.Offset > stream.Length || entry.StoredSize > stream.Length - entry.Offset)
        {
            throw new InvalidDataException("Archive entry source range is outside its PAZ file.");
        }
        stream.Seek(entry.Offset, SeekOrigin.Begin);
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var buffer = ArrayPool<byte>.Shared.Rent(HashBufferSize);
        try
        {
            long remaining = entry.StoredSize;
            long completed = 0;
            long nextProgress = 0;
            if (progress is not null)
            {
                await progress(new ProgressUpdate(0, entry.StoredSize, "prepare_fingerprint", entry.Path))
                    .ConfigureAwait(false);
            }
            while (remaining > 0)
            {
                cancellationToken.ThrowIfCancellationRequested();
                var requested = checked((int)Math.Min(remaining, buffer.Length));
                var read = await stream.ReadAsync(buffer.AsMemory(0, requested), cancellationToken).ConfigureAwait(false);
                if (read <= 0) throw new EndOfStreamException("Archive entry source range ended unexpectedly.");
                hash.AppendData(buffer, 0, read);
                remaining -= read;
                completed += read;
                if (progress is not null && (completed >= nextProgress || remaining == 0))
                {
                    await progress(new ProgressUpdate(completed, entry.StoredSize, "prepare_fingerprint", entry.Path))
                        .ConfigureAwait(false);
                    nextProgress = completed + HashProgressIntervalBytes;
                }
            }
            return Convert.ToHexString(hash.GetHashAndReset()).ToLowerInvariant();
        }
        finally
        {
            ArrayPool<byte>.Shared.Return(buffer);
        }
    }

    private static async Task<PreparedCacheMetadata?> ReadPreparedMetadataAsync(
        string destination,
        CancellationToken cancellationToken)
    {
        try
        {
            await using var stream = new FileStream(
                MetadataPath(destination),
                FileMode.Open,
                FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete,
                16 * 1024,
                FileOptions.Asynchronous | FileOptions.SequentialScan);
            return await JsonSerializer.DeserializeAsync<PreparedCacheMetadata>(stream, cancellationToken: cancellationToken)
                .ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            throw;
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException or JsonException)
        {
            return null;
        }
    }

    private static bool MetadataMatches(
        PreparedCacheMetadata? metadata,
        FileInfo info,
        string sourceSha256) =>
        metadata is not null &&
        metadata.Schema == PreparedMetadataSchema &&
        metadata.Size == info.Length &&
        metadata.LastWriteTimeUtcTicks == info.LastWriteTimeUtc.Ticks &&
        string.Equals(metadata.SourceSha256, sourceSha256, StringComparison.OrdinalIgnoreCase) &&
        metadata.PreparedSha256.Length == 64 &&
        metadata.PreparedSha256.All(Uri.IsHexDigit);

    private static async Task WritePreparedMetadataAsync(
        string destination,
        string sourceSha256,
        string preparedSha256,
        FileInfo info,
        CancellationToken cancellationToken)
    {
        var metadataPath = MetadataPath(destination);
        var staging = $"{metadataPath}.{Guid.NewGuid():N}.tmp";
        try
        {
            // The prepared file itself is flushed to disk before this record is written.
            // The record is not: one that a power cut leaves missing, empty or stale is
            // read as no record or as a mismatch, and the file is then hashed or decoded
            // again. Flushing it too doubled the disk waits of a model's first preview.
            await using (var stream = new FileStream(
                staging,
                FileMode.CreateNew,
                FileAccess.Write,
                FileShare.None,
                16 * 1024,
                FileOptions.Asynchronous))
            {
                await JsonSerializer.SerializeAsync(
                    stream,
                    new PreparedCacheMetadata(
                        PreparedMetadataSchema,
                        sourceSha256,
                        preparedSha256,
                        info.Length,
                        info.LastWriteTimeUtc.Ticks),
                    cancellationToken: cancellationToken).ConfigureAwait(false);
                await stream.FlushAsync(cancellationToken).ConfigureAwait(false);
            }
            File.Move(staging, metadataPath, overwrite: true);
        }
        finally
        {
            TryDelete(staging);
        }
    }

    private static string MetadataPath(string destination) => destination + ".meta.json";

    private static void TryDelete(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            // A later cache prune can remove an abandoned staging file.
        }
    }

    private sealed record PreparedCacheMetadata(
        int Schema,
        string SourceSha256,
        string PreparedSha256,
        long Size,
        long LastWriteTimeUtcTicks);
}
