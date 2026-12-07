# Contributing

Thanks for helping improve Crimson Desert Mod Workbench.

## Before You Open an Issue

- Test on the latest release or beta build first, and check [CHANGELOG.md](CHANGELOG.md) to see if the issue is already fixed.
- Use `Help > Report a Problem...` inside CDMW to prepare a redacted local draft and submit it through a browser verification check to the private inbox (no GitHub account is needed, and no game file contents are uploaded). See [reporting setup and privacy](tools/problem_report_receiver/README.md).
- For crashes or preview failures you want to post on GitHub, you can also attach `Help > Export Diagnostics...` or paste `Help > Copy Latest Problem Summary`. Review any exported files before posting, because public GitHub issues and attachments are visible to everyone.

## Good Bug Reports

Please include:

- App version (`Help > About`) and whether you ran the portable EXE or a source checkout.
- What you were doing when the issue occurred, the expected result, and the actual result.
- Clear steps to reproduce, plus screenshots or logs when helpful.
- Game version and platform, active mod manager/mods, and whether the issue still happens without mods.
- Relevant file or archive paths (never upload copyrighted game archives or DDS payloads).
- For preview or texture issues: the DDS/PNG filename, whether it came from an archive or a loose file, the selected backend/workflow mode, and whether crash capture was enabled in `Settings`.

## Feature Requests

Feature requests are most useful when they describe:

- The modding workflow you are trying to complete.
- What is currently awkward or too manual.
- The exact output or behavior you want CDMW to produce.

## Pull Requests

Small, focused pull requests are much easier to review and merge than large mixed changes.

### Workflow

1. Fork `Ratty123/CDMW-Full`, create a branch from `main`, and open a pull request against `main`.
2. Every pull request requires review and approval from `@Ratty123` before merging into `main`.
3. GitHub Actions checks on external fork PRs wait for maintainer approval before running. Routine CI runs Python 3.14 smoke and focused contract checks (`windows-build.yml`); full nonvisual QA (`exhaustive_tests`) and packaging run by manual dispatch only.

### PR Guidelines

- Keep the scope narrow and avoid unrelated cleanup in the same PR.
- Follow [README.md#build-from-source](README.md#build-from-source) to set up a local development environment and [tests/README.md](tests/README.md) to run the focused tests that own the behavior you changed.
- Name the affected workflows clearly (for example `Archive Browser`, `Create New Item`, `Model Library`, `Icon Creator`, `Mesh Editor`, `Motion & Combat`, `Speed & Prefabs`, `Textures`, `Mod Management`, `Format Explorer`, `Translations`, or `Research`).
- Never commit game archives, extracted game assets, DDS payloads, build output (`build/`, `dist/`), `workspace/`, crash reports, restore points, or machine-local settings.
- Add user-visible changes under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) using its existing `Added` / `Changed` / `Fixed` / `Docs` sections.
- Do not bump `APP_VERSION` (`cdmw/constants.py`) or create version/release changes inside feature or fix PRs.

## Keep Docs Current

1. Search the repository for every feature, command, setting, or workflow name your change touches.
2. Update any affected tracked documentation in the same PR: [README.md](README.md), the nearest `cdmw/**/README.md`, [CHANGELOG.md](CHANGELOG.md), [docs/crimson-desert-research.md](docs/crimson-desert-research.md), and the in-app Help source under `cdmw/ui/shell/about_documentation*.py` when UI controls or workflows change.
3. Do not label a build or version number as "current" or "latest" in prose that will go stale; record the exact build and date checked (for example, `checked on 1.0.0.3663, 2026-11-13`) or link the maintained status section.
4. Note in your PR description which documentation files you checked or updated.

## Research and documentation maintenance

- **Single public research overview:** [docs/crimson-desert-research.md](docs/crimson-desert-research.md) is the single public research overview. Code, schemas, and the nearest feature README own exact operational contracts. Update the affected sections when supported behavior, refusal boundaries, evidence levels, or open questions change; correct superseded conclusions in place instead of appending conflicting notes.
- **Keep evidence levels distinct:** Separate source/code inspection, synthetic fixtures, extracted asset inspection, executable/shader analysis, offscreen rendering, packaged startup, visible UI checks, and real-game observations. Never present synthetic, headless, or preview passes as proof of in-game behavior.
- **Format capability alignment:** When format read/write support changes, update [the capability manifest](schemas/archive_content_capabilities.v1.json) and its owning reader/writer together. You can inspect derived coverage locally with [the format reporting tool](tools/report_format_decode_progress.py).
- **In-app Help and GitHub Wiki parity:** **Help > Documentation** and the GitHub Wiki share the content owned by `cdmw/ui/shell/about_documentation*.py`, translation catalogues across all 13 built-in languages, and diagnostic reference modules. If you edit Help content, validate the export locally with `.\.venv\Scripts\python.exe scripts/export_github_wiki.py --output <draft-folder>` (or `--check` against a Wiki checkout) and `tests/test_wiki_export.py`. Wiki publication is handled separately by the maintainer.
- **Diagnostic error reference:** When user-facing error or diagnostic messages change, regenerate and verify the error index with:
  ```powershell
  .\.venv\Scripts\python.exe scripts/generate_error_reference.py --write
  .\.venv\Scripts\python.exe scripts/audit_error_reference.py
  .\.venv\Scripts\python.exe -m pytest tests/test_error_reference.py tests/test_wiki_export.py --basetemp="$env:TEMP\cdmw-docs"
  ```
- **Repository ignore policy:** `.gitignore` restricts tracked `docs/` content to [docs/crimson-desert-research.md](docs/crimson-desert-research.md) (plus existing tracked files). Do not force-add ignored working notes, plans, or local archives.

## Project Scope

Crimson Desert Mod Workbench focuses on:

- Read-only archive browsing, preview, extraction, and format inspection against the game folder.
- DMM mod folder and `.cdmw` package export across Create New Item, Model Library, Icon Creator, Mesh Editor, Motion & Combat, Speed & Prefabs, Textures, Translations, and Mod Management.
- Never writing new mods directly into the game folder: direct archive patching and legacy game overlays are disabled in favor of DMM, with explicit confirm-before-write actions limited to removing older CDMW installs (`Restore Backup...` and `Remove What an Older CDMW Installed...`).

The project does not aim for silent in-place archive mutation or arbitrary editing across unsupported formats.
