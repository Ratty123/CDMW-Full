# Search File Text

The folder and code keep the older name Text Search. The search field and one Search/Stop
control are on top; source, path, extension and match options fold away under **Options**,
whose heading names what narrows the search. The export bar appears below the results, and
the log is folded. Fold states persist in `text_search/options_open` and
`text_search/log_open`.

Owns Search File Text's UI, results presentation, archive-picker search, and preview
coordination. Keep long-running searches cancellable and off the UI thread.
Search, preview, and export each use shell-owned workers. Export requests use
monotonic IDs, reject stale signals, bound queued progress, and atomically
publish each extracted/copied file after cancellation checks.

Preview Find retains every match for its count and next/previous navigation,
but draws a bounded set of highlights around the active match. Cursor positions
account for UTF-16 offsets so emoji and supplementary characters do not shift
selection. Shared code previews follow the same rules.

Both searches read the query and filters the same way. A path filter without
`*` or `?` matches anywhere in the path, ignoring case. With a wildcard it
matches the file name (`*.xml`), or, when it contains a slash, the path from
any folder (`object/*`); a leading slash anchors it at the archive root. Regex
`^` and `$` apply to each line, CRLF line ends included, and empty matches are
skipped. `cdmw/core/text_search.py` and the worker's `ArchiveTextSearchService`
own these rules; `text_search_matching_rules` and the parity cases in
`tests/test_text_search_async_io.py` keep them aligned.

The default extensions start with the game's own text files (`.pac_xml`, `.app_xml`,
`.html` and others). A setting saved with the earlier default follows the new one; a
list the user typed stays. A search that stopped at its match limit says so.

With the standalone archive backend, archive searches stream bounded match
batches from the resident catalogue service. Results retain only session and
entry IDs; preview prepares one entry and archive-result export sends entry IDs
back to the worker. Loose-folder search and the legacy `set_archive_entries`
compatibility path remain unchanged during the shadow release.
