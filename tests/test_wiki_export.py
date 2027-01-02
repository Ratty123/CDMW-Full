from __future__ import annotations

import io
import os
import re
import html
from pathlib import Path
from urllib.parse import unquote

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from scripts.export_github_wiki import (
    BUILTIN_LANGUAGES, PAGE_TOPICS, WIKI, DocumentParser, _blocks,
    _translate_html, build_pages, page_slug,
    build_manuals, build_reference_assets, manual_path, manual_slug,
    _emphasize_controls, _emphasize_paired, _is_instruction, _readable_guide, _sentences,
)


@pytest.fixture(scope="module")
def wiki_pages():
    return build_pages()


@pytest.fixture(scope="module")
def wiki_manuals(wiki_pages):
    return build_manuals(wiki_pages)


def test_export_rejects_a_help_topic_missing_from_the_wiki(monkeypatch):
    from cdmw.ui.shell.about_documentation_en import AboutDocumentationEnglishMixin

    original = AboutDocumentationEnglishMixin._build_about_sections
    monkeypatch.setattr(AboutDocumentationEnglishMixin, "_build_about_sections", lambda self: [
        *original(self),
        {"id": "new_unmapped_guide", "title": "New guide", "html": "<p>New instructions.</p>"},
    ])
    with pytest.raises(ValueError, match="Unmapped Help documentation topics: new_unmapped_guide"):
        build_pages()


def test_reverse_search_workflow_and_limits_are_translated_in_every_manual(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog
    sources = (
        "Select a texture, sound, animation clip, blend space, action chart or sequence, open Asset Family, and click Find references to search supported files in the loaded archives.",
        "Review Confirmed references separately from Name-based guesses. Incoming files appear in Used By and Asset Family without becoming automatic export dependencies.",
        "Confirmed references identifies explicit paths or Wwise media IDs. An ID does not identify the language or archive override used at runtime. Complete event, music and gameplay-trigger chains are not reconstructed.",
        "Sound searches check banks and text metadata first. Bank IDs match numeric .wem filenames; named sounds need a path or filename reference.",
        "The search is read-only and cancellable. Files above 32 MiB are skipped; searches continue in bounded batches without a fixed total byte limit, up to 2,000 results. Review skipped, unreadable and unsupported counts; no matches does not mean unused.",
        "Action charts, blend spaces and sequences store clips and sub-charts relative to the folders the game reads them from. Those paths count as confirmed references, and an action chart's Asset Family lists the clips, blend spaces, sub-charts and prefabs it names.",
        "Asset Family lists a clip's event metadata, distance LOD and other voice-language copies as Path layout. A lip-sync clip and the voice line with the same name and language are paired as Line name; neither file names the other. Wwise sound details show the codec, length, loop points and markers.",
    )
    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        page = wiki_pages[page_slug("Archive-Browser", language.code) + ".md"]
        for source in sources:
            translated = translations[source]
            assert language.code == "en" or translated != source
            # The exporter may split sentences or emphasize control names.
            assert translated.split(". ")[0] in page.replace("**", "")


def test_path_list_export_is_translated_in_every_manual(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    sources = (
        "Choose Actions > Export File Paths... to save a TXT or CSV reference without extracting any file contents.",
        "Choose All files, Filtered results, Selected files (up to 4,096), or Selected folder (including subfolders). Filtered and folder exports use the last applied Search and include matching rows beyond the visible page.",
        "TXT writes one archive-relative path per line. CSV adds filename, package and source_pamt columns. Duplicate paths are retained so archive copies remain distinguishable.",
        "All files includes only the loaded catalogue; ignored folders stay excluded. Cancel leaves an existing destination unchanged. The list does not add mod-manager installation prefixes.",
    )
    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        page = wiki_pages[page_slug("Archive-Browser", language.code) + ".md"].replace("**", "")
        for source in sources:
            translated = translations[source]
            assert language.code == "en" or translated != source
            assert translated.split(". ")[0] in page


def test_dye_material_guidance_uses_the_localized_controls_in_every_manual(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        page = wiki_pages[page_slug("Archive-Browser", language.code) + ".md"].replace("**", "")
        for label in ("Edit Dye Materials...", "All tags in this slot", "Adjust cloth shading"):
            assert language.code == "en" or translations[label] != label
            assert translations[label] in page
        assert translations["Leather"] in page and ".pac" in page
        assert "Cloth_Ver2" in page and ".pac_xml" in page


def test_archive_glb_export_guidance_is_translated_in_every_manual(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        source = next(key for key in translations if key.startswith("Choose Export > Export Model... for one PAC"))
        translated = translations[source]
        assert language.code == "en" or translated != source
        page = wiki_pages[page_slug("Archive-Browser", language.code) + ".md"].replace("**", "")
        assert translated in page
        assert translations["Export Model..."] in translated
        assert translations["Allow export without a skeleton"] in page


def test_armor_mashup_tutorial_is_translated_and_linked_from_mesh_editor(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog
    from cdmw.ui.shell.help_dialogs import AboutDialog

    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        name = page_slug("Armor-Mashup", language.code)
        page = wiki_pages[name + ".md"].replace("**", "")
        title = translations["Armor mashup tutorial"]
        assert language.code == "en" or title != "Armor mashup tutorial"
        assert title in page
        for label in ("Export Model...", "New part", "Cancel Import", "Keep Imported Weights", "Fit to Original",
                      "Set / Flood"):
            assert translations[label] in page, (language.code, label)
        assert "shoulder.glb" in page and "glTF Binary (.glb)" in page
        assert name in wiki_pages[page_slug("Mesh-Editor", language.code) + ".md"]
    assert AboutDialog._section_category({"id": "mesh_armor_mashup"}) == "Mesh & Placement"


def test_dmm_texture_registry_guidance_is_translated_in_every_manual(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    source = ("DMM exports include the texture files inside the mod archive. "
              "They omit meta/0.pathc because DMM registers the textures when mounting.")
    for language in BUILTIN_LANGUAGES:
        translated = load_builtin_catalog(language.code)["translations"][source]
        assert language.code == "en" or translated != source
        page = wiki_pages[page_slug("Create-New-Item", language.code) + ".md"].replace("**", "")
        assert translated.split(". ")[0] in page
        assert "meta/0.pathc" in page


def test_settings_files_guidance_and_links_survive_export_without_local_paths(wiki_pages, wiki_manuals):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    for language in BUILTIN_LANGUAGES:
        translations = load_builtin_catalog(language.code)["translations"]
        page = wiki_pages[page_slug("Settings-and-Profiles", language.code) + ".md"]
        manual = wiki_manuals[manual_path(language.code)]
        assert '<a id="settings_files"></a>' in page and '<a id="settings_files"></a>' in manual
        for text in (
            "Settings, Files & Dependencies", "External requirements",
            "The app stores its local settings and archive cache beside the executable or local source checkout.",
        ):
            assert translations[text] in page
        for filename in ("CrimsonDesertModWorkbench.cfg", "workspace/cache", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
            assert f"`{filename}`" in page
        assert not re.search(r"[A-Z]:[\\/]", page.replace("https://", ""))
        faq = wiki_pages[page_slug("FAQ", language.code) + ".md"]
        assert page_slug("Settings-and-Profiles", language.code) + "#settings_files" in faq


def test_compact_pamt_reader_limit_is_translated_in_help_and_wiki(wiki_pages):
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    source = "A compact PAMT extension table may omit its final zero byte if its declared size matches exactly. Invalid tables are still rejected; archive writes remain unsupported."
    for language in BUILTIN_LANGUAGES:
        translated = load_builtin_catalog(language.code)["translations"][source]
        assert translated
        if language.code != "en":
            assert translated != source
        page = wiki_pages[page_slug("Archive-Browser", language.code) + ".md"]
        assert translated.split(". ")[0] in page


def test_manuals_have_one_native_named_page_per_language_and_29_guide_entries(wiki_manuals):
    assert len(wiki_manuals) == 28
    assert set(wiki_manuals) == {
        *(manual_path(language.code) for language in BUILTIN_LANGUAGES),
        *(Path(manual_path(language.code)).with_name("_Sidebar.md").as_posix() for language in BUILTIN_LANGUAGES),
        "Languages.md", "_Sidebar.md", "_Footer.md",
    }
    assert "de/Deutsch.md" in wiki_manuals and "ja/日本語.md" in wiki_manuals
    for language in BUILTIN_LANGUAGES:
        body = wiki_manuals[manual_path(language.code)]
        guides = re.findall(r'<a id="guide-([^"]+)"></a>', body)
        assert set(guides) == {page.lower() for page in PAGE_TOPICS}
        assert len(guides) == len(PAGE_TOPICS) == 26
        assert body.count("](#contents)") == 26
        assert "> [!WARNING]" in body and "> [!IMPORTANT]" in body
    assert "<details>" not in wiki_manuals["_Sidebar.md"]


def test_each_manual_has_localized_contents_sidebar_and_opens_with_home(wiki_manuals):
    from scripts.export_github_wiki import load_builtin_catalog, manual_url

    for language in BUILTIN_LANGUAGES:
        path = manual_path(language.code)
        body = wiki_manuals[path]
        sidebar = wiki_manuals[Path(path).with_name("_Sidebar.md").as_posix()]
        translate = load_builtin_catalog(language.code)["translations"].get
        assert sidebar.startswith("### " + translate("Contents", "Contents"))
        assert f"[{translate('Start Here', 'Start Here')}]({manual_url(language.code, 'start-here')})" in sidebar
        assert f"[{translate('Overview', 'Overview')}]({manual_url(language.code, 'overview')})" in sidebar
        independent_title = translate("Independent items")
        assert independent_title and independent_title in sidebar and independent_title in body
        if language.code != "en":
            assert independent_title != "Independent items"
        assert len(re.findall(r"\]\([^\n]+#guide-", sidebar)) == 26
        assert "/Languages" not in sidebar and "🌐" not in sidebar
        assert all(url.startswith(manual_url(language.code) + "#") for url in re.findall(r"\]\(([^)]+)\)", sidebar))
        assert re.search(r"^## (.+)$", body, re.MULTILINE)[1] == translate("Home", "Home")
        assert body.index("</details>") < body.index('<a id="guide-home"></a>')
        assert '<a id="start-here"></a>' in body
        assert f"[{language.display_name}]({manual_url(language.code)})" in wiki_manuals["Languages.md"]


def test_each_manual_has_one_documentation_index_heading(wiki_manuals):
    from scripts.export_github_wiki import load_builtin_catalog

    for language in BUILTIN_LANGUAGES:
        body = wiki_manuals[manual_path(language.code)]
        title = load_builtin_catalog(language.code)["translations"]["Documentation Index"]
        headings = re.findall(r"^#{2,6} (.+)$", body, re.MULTILINE)
        assert headings.count(title) == 1, language.code
        index = body.split('<a id="guide-tools-and-navigation"></a>', 1)[1].split("\n\n---", 1)[0]
        assert index.startswith("\n\n## " + title + "\n"), language.code
        assert "](#guide-archive-browser) |" in index, language.code
        assert "](#guide-mesh-editor) |" in index, language.code


def test_manual_links_resolve_to_the_reduced_page_set_and_unique_section_ids(wiki_manuals):
    public_pages = {Path(name).name: body for name, body in wiki_manuals.items() if Path(name).name != "_Sidebar.md"}
    for filename, body in wiki_manuals.items():
        anchors = re.findall(r'<a id="([^"]+)"></a>', body)
        assert len(anchors) == len(set(anchors)), filename
        for target in re.findall(r"\]\(([^)]+)\)", body):
            if target.startswith(WIKI):
                page, _, anchor = target[len(WIKI):].partition("#")
                destination = unquote(page) + ".md"
                assert destination in public_pages, (filename, target)
                if anchor:
                    assert f'<a id="{anchor}"></a>' in public_pages[destination], (filename, target)
            elif target.startswith("#"):
                assert target[1:] in anchors, (filename, target)


def test_consolidation_preserves_every_guides_visible_text(wiki_pages, wiki_manuals):
    def content_text(text):
        lines = []
        for line in text.splitlines():
            if not line.strip() or line == "---" or line.startswith(("[⌂ ", "🌐 ", "CDMW `", "[↑ ")) or re.fullmatch(r"\*\*[^*]+\*\*", line):
                continue
            line = re.sub(r"^> ?", "", line)
            if re.fullmatch(r"\[![A-Z]+\]", line) or re.fullmatch(r"\*\*(?:ℹ️|⚠️) [^*]+\*\*", line):
                continue
            line = re.sub(r"^(?:- |\d+\. )", "", line)
            line = re.sub(r"\]\([^)\n]+\)", "]", line)
            line = re.sub(r"<a id=\"[^\"]+\"></a>", "", line)
            line = re.sub(r"</?(?:details|summary|strong)>", "", line)
            lines.append(re.sub(r"^#{1,6} ", "", line).replace("**", ""))
        return re.sub(r"\s+", "", html.unescape("".join(lines)))

    for language in BUILTIN_LANGUAGES:
        manual = wiki_manuals[manual_path(language.code)]
        sections = dict(re.findall(
            r'<a id="guide-([^"]+)"></a>\n\n## [^\n]+\n\n(.*?)(?=\n\n---\n\n(?:<a id="guide-|CDMW `))',
            manual, re.DOTALL,
        ))
        assert len(sections) == 26
        for page in PAGE_TOPICS:
            old = wiki_pages[page_slug(page, language.code) + ".md"].split("\n", 1)[1]
            assert content_text(old) == content_text(sections[page.lower()]), (language.code, page)


def test_procedures_are_steps_with_separate_limits_and_optional_details(wiki_manuals):
    body = wiki_manuals["Home.md"]
    vertex = body.split('<a id="mesh_editor-5"></a>', 1)[1].split("</details>", 1)[0]
    assert "1. Open the Vertex tab, below the **Parts** list" in vertex
    assert "1. Inspect **Position**, **UV Coordinates**, **Normals**, and **Skin Weights**" in vertex
    assert "- **Discard** clears pending inputs." in vertex
    assert "1. **Discard**" not in vertex
    assert "> **ℹ️ Info**\n>\n> - Editing depends" in vertex
    assert "[!NOTE]" not in vertex
    assert "UV1 and vertex colours are not editable." in vertex
    assert "<summary><strong>Vertex Parameters</strong></summary>" in body
    assert "<summary><strong>Authored cloth profiles</strong></summary>" in body
    assert "##### Do I need to install a DDS converter?" in body
    for language in BUILTIN_LANGUAGES:
        manual = wiki_manuals[manual_path(language.code)]
        assert manual.count("<details>") == manual.count("</details>")


def test_faq_answers_stay_compact_in_every_language(wiki_pages, wiki_manuals):
    for language in BUILTIN_LANGUAGES:
        source = wiki_pages[page_slug('FAQ', language.code) + '.md']
        faq = wiki_manuals[manual_path(language.code)].split('<a id="guide-faq"></a>', 1)[1]
        faq = faq.split('\n\n---', 1)[0]
        questions = re.findall(r'^\*\*(.+?)\*\* ', source, re.MULTILINE)
        assert questions
        assert re.findall(r'^##### (.+)$', faq, re.MULTILINE) == questions
        assert not re.search(r'^(?:1\. |- |> )', faq, re.MULTILINE), language.code


def test_sentence_formatting_preserves_code_versions_ellipsis_and_cjk_punctuation():
    assert _sentences("Use Import Replacement... for the mesh. Keep `.cditem` v2. Reopen `mesh.pac`.") == [
        "Use Import Replacement... for the mesh.", "Keep `.cditem` v2.", "Reopen `mesh.pac`.",
    ]
    assert _sentences("変更を適用します。元のファイルを保持します。") == ["変更を適用します。", "元のファイルを保持します。"]
    with pytest.raises(ValueError, match="Documentation block structure differs: de"):
        _readable_guide("First.\n\nSecond.", "Zuerst.\n\nZweitens.\n\nDrittens.", "de")


def test_readable_guide_keeps_discard_separate_from_required_editing_steps():
    source = (
        '<a id="vertex"></a>\n\n## Vertex Parameters\n\n'
        'Open the Vertex tab, below the Parts list, and select vertices. '
        'Inspect Position, enter changes, then choose Apply. Discard clears pending inputs.\n\n'
        'Editing depends on the format. Unsupported channels remain read-only.'
    )
    rendered = _readable_guide(source, source, "en", mesh=True)
    assert rendered.startswith('<a id="vertex"></a>\n\n<details>')
    assert "1. Open the Vertex tab, below the **Parts** list" in rendered
    assert "1. Inspect **Position**" in rendered
    assert "- **Discard** clears pending inputs." in rendered
    assert "1. **Discard**" not in rendered
    assert "> **ℹ️ Info**\n>\n> - Editing depends" in rendered


def test_existing_details_use_portable_localized_callouts():
    source = '<details>\n<summary>Advanced</summary>\n\nEditing depends on the format. Unsupported channels remain read-only.\n\n</details>'
    rendered = _readable_guide(source, source, "fr")
    assert "> **ℹ️ Informations**" in rendered
    assert "[!NOTE]" not in rendered


def test_korean_procedures_split_sentences_without_emphasizing_word_fragments(wiki_manuals):
    assert _sentences("변경을 적용하세요. 원본을 유지하세요.") == ["변경을 적용하세요.", "원본을 유지하세요."]
    assert _emphasize_controls("지원되는 원본을 유지하세요. 원 도구를 선택하세요.", "ko") == (
        "지원되는 원본을 유지하세요. **원** 도구를 선택하세요."
    )
    assert _emphasize_controls("정점 매개변수를 열고 적용을 선택하세요.", "ko") == (
        "**정점 매개변수**를 열고 **적용**을 선택하세요."
    )
    vertex = wiki_manuals["ko/한국어.md"].split('<a id="mesh_editor-5"></a>', 1)[1].split("</details>", 1)[0]
    assert vertex.count("\n1. ") == 2
    assert "지**원**" not in vertex


def test_fit_and_parts_controls_are_emphasized_whole_and_described_controls_are_not_steps():
    assert _emphasize_controls("A line under Fit all enabled garments says why.", "en") == (
        "A line under **Fit all enabled garments** says why.")
    assert _emphasize_controls("Turn off Use the authored body and Take weights from the body.", "en") == (
        "Turn off **Use the authored body** and **Take weights from the body**.")
    assert _emphasize_controls("Move away to clear the highlight. Use Move.", "en") == (
        "Move away to clear the highlight. Use **Move**.")
    assert not _is_instruction("Open Parts on hover is below the color options in Parts and is off by default.")
    assert _is_instruction("Open Parts to find Part colors and Island colors above either list.")


def test_adjacent_cjk_controls_share_one_emphasis(wiki_manuals):
    # Two control names with no space between them must not render literal asterisks.
    assert _emphasize_controls("出力設定を確認します。", "ja") == "**出力設定**を確認します。"
    assert _emphasize_controls("请确认**输出**设置。", "zh-Hans").count("****") == 0
    for name in ("ja/日本語.md", "zh-Hans/简体中文.md", "zh-Hant/繁體中文.md", "ko/한국어.md"):
        assert "****" not in wiki_manuals[name], name


def test_cjk_prose_bolds_only_the_controls_the_english_source_marks(wiki_manuals):
    # 位置 ("Position") and 输出 ("Output") are also ordinary words in running Chinese.
    source = "Inspect Position, enter changes, then choose Apply. Open the output folder to view the result."
    translated = "检查位置，输入更改，然后选择应用。打开输出文件夹查看结果位置。"
    assert _emphasize_paired(_sentences(translated), _sentences(source), "zh-Hans") == [
        "检查**位置**，输入更改，然后选择**应用**。", "打开输出文件夹查看结果位置。",
    ]
    # One English Settings: the quoted 設定 is the control, not the one in アプリ設定.
    assert _emphasize_paired(
        ["保存されたアプリ設定を現在の「設定」に再読み込みします。"],
        ["Saved app settings reload into the live Settings."], "ja",
    ) == ["保存されたアプリ設定を現在の「**設定**」に再読み込みします。"]
    # Equal sentence counts can still be regrouped; the control moves one sentence earlier.
    source = "An item package will not load after a game update. Prefabs saved with Duplicate this object in 0.11.0-alpha.31 are damaged; redo those edits."
    translated = "게임 업데이트 후에는 아이템 패키지가 로드되지 않습니다. 0.11.0-alpha.31에서 이 객체 복제로 저장한 프리팹은 손상되었습니다. 해당 편집을 다시 하세요."
    assert "**이 객체 복제**로" in _emphasize_paired(_sentences(translated), _sentences(source), "ko")[0]
    english = wiki_manuals["Home.md"].count("**Position**")
    for name, label in (("ja/日本語.md", "位置"), ("ko/한국어.md", "위치"), ("zh-Hans/简体中文.md", "位置"), ("zh-Hant/繁體中文.md", "位置")):
        assert wiki_manuals[name].count("**" + label + "**") <= english, name


def test_manual_migration_requires_every_source_guide(wiki_pages):
    incomplete = dict(wiki_pages)
    del incomplete["Mesh-Editor-ja.md"]
    with pytest.raises(ValueError, match="Missing source Wiki guides: Mesh-Editor-ja.md"):
        build_manuals(incomplete)


def test_all_14_locales_have_complete_guides_and_same_language_navigation(wiki_pages):
    assert len(BUILTIN_LANGUAGES) == 13
    assert len(wiki_pages) == 26 * 13 + 3
    for language in BUILTIN_LANGUAGES:
        for page in PAGE_TOPICS:
            name = page_slug(page, language.code)
            body = wiki_pages[name + ".md"]
            assert body.startswith("# ")
            assert f"({WIKI}{page_slug('Home', language.code)})" in body
            assert not re.search(r"[A-Z]:[\\/]", body.replace("https://", ""))
        item = wiki_pages[page_slug("Create-New-Item", language.code) + ".md"]
        mesh = wiki_pages[page_slug("Mesh-Editor", language.code) + ".md"]
        assert item.count('<a id="new_item_studio-') >= 8
        assert mesh.count('<a id="mesh_editor-') >= 13
        headings = re.findall(r"^#{2,3} (.+)$", mesh, re.MULTILINE)
        assert len(headings) == len(set(headings)), (language.code, headings)
        assert "> [!WARNING]" in item
        assert "> [!IMPORTANT]" in mesh
        assert "65" in item and ".cdmw" in item
        assert "_CDMW_VERTEX_ID" in mesh and "CDMW_VERTEX_ID" in mesh
        assert '<a id="new_item_studio-7"></a>' in item
        assert '<a id="mesh_editor-10"></a>' in mesh


def test_all_page_links_and_explicit_section_anchors_resolve(wiki_pages):
    for filename, body in wiki_pages.items():
        for target in re.findall(r"\]\(([^)]+)\)", body):
            if target.startswith(WIKI):
                page, _, anchor = target[len(WIKI):].partition("#")
                assert page + ".md" in wiki_pages, (filename, target)
                if anchor:
                    assert f'<a id="{anchor}"></a>' in wiki_pages[page + ".md"], (filename, target)
            elif target.startswith("#"):
                assert f'<a id="{target[1:]}"></a>' in body, (filename, target)


def test_translated_prose_cannot_silently_fall_back_to_english():
    with pytest.raises(ValueError, match="Untranslated de documentation"):
        _translate_html("<p>This guide has untranslated prose.</p>", "de", {})


def test_html_conversion_preserves_tables_inline_spacing_and_topic_links():
    body = '<p>Use <b>Build Mod</b> next.</p><table><tr><th>Name</th><th>Link</th></tr><tr><td>A</td><td><a href="topic:mesh_editor">Mesh</a></td></tr></table>'
    rendered = _blocks(DocumentParser(body).root, "fr")
    assert "Use **Build Mod** next." in rendered
    assert "| Name | Link |\n| --- | --- |" in rendered
    assert f"({WIKI}Mesh-Editor-fr#mesh_editor)" in rendered


def test_html_conversion_escapes_prose_asterisks_but_not_code():
    body = "<p>Use *.xml or object/* with <code>*.json</code> and <i>this</i>.</p>"
    rendered = _blocks(DocumentParser(body).root, "en")
    assert r"Use \*.xml or object/\* with `*.json` and *this*." in rendered


def test_export_output_stays_in_the_named_folder_and_check_detects_stale_page(tmp_path, monkeypatch, capsys):
    from scripts.export_github_wiki import main

    folder = tmp_path / "wiki"
    monkeypatch.setattr("sys.argv", ["export_github_wiki.py", "--output", str(folder)])
    assert main() == 0
    assert {file.relative_to(folder).as_posix() for file in folder.rglob("*.md")} == set(build_manuals())
    monkeypatch.setattr("sys.argv", ["export_github_wiki.py", "--output", str(folder), "--check"])
    assert main() == 0
    (folder / "Home.md").write_text("stale", encoding="utf-8")
    assert main() == 1
    assert "Stale Wiki pages: Home.md" in capsys.readouterr().out
    (folder / "ja/日本語.md").write_text("stale", encoding="utf-8")
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr("sys.stdout", console)
    assert main() == 1
    console.flush()
    assert "ja/\\u65e5\\u672c\\u8a9e.md" in console.buffer.getvalue().decode("cp1252")


def test_migration_removes_only_known_legacy_pages_with_explicit_flag(tmp_path, monkeypatch, wiki_pages):
    from scripts.export_github_wiki import main

    source = tmp_path / "published"
    source.mkdir()
    for name, body in wiki_pages.items():
        (source / name).write_text(body, encoding="utf-8")
    output = tmp_path / "manuals"
    output.mkdir()
    obsolete = output / "Archive-Browser.md"
    obsolete.write_text("old generated guide", encoding="utf-8")
    old_manual = output / "Deutsch.md"
    old_manual.write_text("old manual with shared sidebar", encoding="utf-8")
    unrelated = output / "Personal-notes.md"
    unrelated.write_text("keep this", encoding="utf-8")
    arguments = ["export_github_wiki.py", "--source-wiki", str(source), "--output", str(output)]
    monkeypatch.setattr("sys.argv", arguments)
    assert main() == 1
    assert obsolete.exists() and old_manual.exists() and not (output / "Home.md").exists()
    monkeypatch.setattr("sys.argv", arguments + ["--replace-legacy"])
    assert main() == 0
    assert not obsolete.exists() and unrelated.read_text(encoding="utf-8") == "keep this"
    assert not old_manual.exists() and (output / "de/Deutsch.md").exists()
    monkeypatch.setattr("sys.argv", arguments + ["--check"])
    assert main() == 0
    obsolete.write_text("unexpected old guide", encoding="utf-8")
    assert main() == 1


@pytest.mark.parametrize("language", BUILTIN_LANGUAGES, ids=lambda language: language.code)
def test_in_app_browser_renders_the_expanded_guides_in_each_locale(tmp_path, language, wiki_pages):
    from PySide6.QtWidgets import QApplication
    from cdmw.ui.localization import UiLocalizer
    from cdmw.ui.shell.about_documentation_en import AboutDocumentationEnglishMixin
    from cdmw.ui.shell.help_dialogs import AboutDialog

    app = QApplication.instance() or QApplication([])
    builder = AboutDocumentationEnglishMixin()
    builder.settings_file_path = "CrimsonDesertModWorkbench.cfg"
    builder.archive = type("Archive", (), {"archive_cache_root": "workspace/cache"})()
    sections = builder._build_about_sections()
    dialog = AboutDialog(None, title="Documentation", intro_html="", sections=sections)
    localizer = UiLocalizer(language_dir=tmp_path / language.code, language_code=language.code)
    try:
        dialog.select_section("contributing")
        localizer.apply(dialog)
        assert localizer.translate("Contributing") in dialog.browser.toPlainText()
        sync_rule = "Keep Help and the GitHub Wiki aligned in all 13 languages whenever either is edited. Before exporting, compare the latest published Wiki with the shared documentation source and bring any GitHub-only corrections back into Help and its translations. Regenerate and check every guide and diagnostic reference, then verify the published Wiki after an authorized update. Existing executables keep the Help they were built with until rebuilt."
        translated = localizer.translate(sync_rule)
        assert translated != sync_rule or language.code == "en"
        assert translated in dialog.browser.toPlainText()
        assert translated in wiki_pages[page_slug("Contributing", language.code) + ".md"]
        dialog.select_section("window_layout")
        localizer.apply(dialog)
        discord_guide = "In Compact, choose Discord above Help in the sidebar to open the community invite in your default browser."
        translated = localizer.translate(discord_guide)
        assert translated != discord_guide or language.code == "en"
        assert translated in dialog.browser.toPlainText()
        assert translated in wiki_pages[page_slug("Settings-and-Profiles", language.code) + ".md"]
        for topic, page, guidance in (
            ("morph_refit", "Morph-and-Refit",
             "In builds after 0.12.0-alpha.18, choose Continue Editing on a .pac garment replacement draft, "
             "then Load Body. Reopen the combined draft in the same build or a newer one to keep part "
             "exclusions and companion files."),
            ("new_item_studio", "Create-New-Item",
             "If a table fails to display, choose Retry when available to reopen the same item. "
             "Check whether Build plan finished before running it again."),
        ):
            dialog.select_section(topic)
            localizer.apply(dialog)
            translated = localizer.translate(guidance)
            assert translated != guidance or language.code == "en"
            assert translated in dialog.browser.toPlainText()
            assert translated in html.unescape(wiki_pages[page_slug(page, language.code) + ".md"])
        for topic in ("new_item_studio", "mesh_editor"):
            dialog.select_section(topic)
            localizer.apply(dialog)
            body = dialog.browser.toPlainText()
            source = "Saved drafts and built mods" if topic == "mesh_editor" else "Distribution"
            assert localizer.translate(source) in body
            source_paragraph = (
                "A draft keeps its Undo history after CDMW closes, up to 64 steps and 256 MiB a draft; the unfinished "
                "edits kept for a crash count toward the 256 MiB, up to half of it, and never push out the three newest steps. Texture and material files that drafts share do not count. Undo goes back through the edits you finished, and Redo forward again. Edits that were not finished come back in the editor as one step, Recovered edits. A mesh opened from disk has no draft and keeps its history only while it is open."
                if topic == "mesh_editor" else
                "Start with a template from the same equipment family. Keep its original model for a first test, set a name, choose one supported shop route, then build a separate package. This checks identity and distribution before you add imported geometry, materials or effects."
            )
            assert localizer.translate(source_paragraph) in body
            if topic == "mesh_editor":
                for hover_guide in (
                    "Part colors and Island colors are in the ⋯ menu above the Parts list and under View > Display. They also work outside Morph & Refit. Matching swatches identify parts and islands; turn the active color option off to return to the normal display.",
                    "Island colors applies in Edit view and keeps selection, pending fitting edits, textures and exports unchanged. New local geometry stays gray until its island data updates.",
                    "Open Parts on hover is in the same ⋯ menu and is off by default. Enable it to open a collapsed Inspector when hovering a visible surface; saved choices are retained. Open lists still highlight and reveal matching names while keeping the chosen Parts or Mesh islands tab. Selection and pending fitting edits stay unchanged.",
                    "Hover an island name in Mesh islands or Morph & Refit > Choose mesh islands to highlight only that island in the viewport. Hover a visible island in the viewport to highlight and reveal its name in the open lists. Move away to clear the highlight. Selection and pending fitting edits stay unchanged; hidden geometry stays hidden.",
                ):
                    translated = localizer.translate(hover_guide)
                    assert translated in body
                    assert translated in wiki_pages[page_slug("Mesh-Editor", language.code) + ".md"]
                output_guide = "Output, beside Finish Edit Mesh, shows the route Finish follows. Open it to switch between Exact and Free Edit, choose a Free Edit package folder, or open a package in CDMW."
                translated = localizer.translate(output_guide)
                assert translated != output_guide or language.code == "en"
                assert translated in body
                assert translated in wiki_pages[page_slug("Mesh-Editor", language.code) + ".md"]
            if topic == "new_item_studio":
                definition_guide = "Extended item definition groups text and knowledge, linked items and bundles, flags, equipment and sharpness, presentation, and world/economy fields. Load definition references, select a field and check Override selected field. Edit Value; select lists to add entries or select rows to remove them. Uncheck to inherit; an overridden empty list clears. Secondary descriptions need a source item with an existing secondary description; language overrides fall back to English or source text. These settings require item.definition version 1 and preserve earlier packages. Missing or ambiguous references refuse. Raw selectors, money identifiers, routing, respawn units and game/save effects remain unverified."
                translated = localizer.translate(definition_guide)
                assert translated in body
                assert translated in wiki_pages[page_slug("Create-New-Item", language.code) + ".md"]
                if language.code != "en": assert translated != definition_guide
        assert "_CDMW_VERTEX_ID" in dialog.browser.toPlainText()
        dialog.select_section("archive_browser")
        localizer.apply(dialog)
        dds_failure_guide = "If a DDS preview shows raw bytes, open Details and include the file path and the Decoded preview failed line in your report. Readable strings alone do not identify the decoding error."
        translated = localizer.translate(dds_failure_guide)
        assert translated != dds_failure_guide or language.code == "en"
        assert translated in dialog.browser.toPlainText()
        assert translated in wiki_pages[page_slug("Archive-Browser", language.code) + ".md"]
        retry_guide = "Reopen the DDS entry or choose Refresh to retry a failed preview. Raw-byte fallbacks are not saved as successful previews."
        translated = localizer.translate(retry_guide)
        assert translated != retry_guide or language.code == "en"
        assert translated in dialog.browser.toPlainText()
        assert translated in wiki_pages[page_slug("Archive-Browser", language.code) + ".md"]
        dialog.select_section("archive_guides")
        localizer.apply(dialog)
        for extraction_guide in (
            "Select any file types with Ctrl or Shift, then right-click a selected row and choose Extract Selected. Mixed formats are supported.",
            "Choose Extract Filtered from Actions or a file's right-click menu to extract every result of the applied search, including unloaded pages. Apply changed filters with Search first.",
            "Right-click a folder and choose Export Folder... to extract its matching contents and subfolders.",
            "Set the Extract to folder in Settings > Paths, then review the destination. If the folder already holds files, one question asks whether to replace files of the same name, keep both, or empty the folder first. Files keep their original formats and folder paths; OBJ/FBX conversion is separate.",
            "Individual file selections are limited to 4,096 rows. Use Extract Filtered or Export Folder... for larger sets.",
        ):
            translated = localizer.translate(extraction_guide)
            assert translated != extraction_guide or language.code == "en"
            assert translated in dialog.browser.toPlainText()
            assert translated in wiki_pages[page_slug("Archive-Browser", language.code) + ".md"]
        dialog.select_section("error_code_library")
        localizer.apply(dialog)
        body = dialog.browser.toPlainText()
        assert localizer.translate("Error Code Library") in body
        assert localizer.translate("Archive operations") in body
        assert "MAT_ROLE_ACK_TIMEOUT" in body
        assert "permission_denied" in body
        literal = "An effect is named `<stem>.<kind>.effect`, with a shipped level, action, gimmick, system or sequencer reference."
        assert literal in body
        guide = wiki_pages[page_slug("Error-Code-Library", language.code) + ".md"]
        assert "MAT_ROLE_ACK_TIMEOUT" in guide
        # Verbatim messages live in the group's linked reference file, which the assets test
        # checks message by message; the page links to it.
        from cdmw.ui.shell.error_reference_data import ERROR_REFERENCE
        owner = next(row for row in ERROR_REFERENCE if any(literal in m for m in row["messages"]))
        assert f"/reference/{language.code}/codes-{owner['group']}.txt" in guide
        for topic, needle in (("error_messages_textures", "native"), ("external_errors", "0xC0000005")):
            dialog.select_section(topic)
            localizer.apply(dialog)
            plain = dialog.browser.toPlainText()
            assert needle in plain
            section = next(s for s in sections if s['id'] == topic)
            assert localizer.translate(section['title']) in plain
            assert localizer.translate(section['title']) in guide
        dialog.select_section('new_item_studio')
        localizer.apply(dialog)
        import json
        english=json.loads((Path(__file__).resolve().parents[1]/'cdmw/resources/localization/en.json').read_text(encoding='utf-8'))['translations']
        for prefix in ('Additional item behavior covers classification,','Write stock item package exports the current combat'):
            guide=next(key for key in english if key.startswith(prefix))
            translated=localizer.translate(guide)
            assert translated in dialog.browser.toPlainText()
            assert translated in wiki_pages[page_slug('Create-New-Item',language.code)+'.md']
            if language.code!='en': assert translated!=guide
        dialog.select_section('faq')
        localizer.apply(dialog)
        faq = next(section for section in sections if section['id'] == 'faq')
        plain = dialog.browser.toPlainText()
        for question in re.findall(r'<p><b>(.*?)</b><br/>', faq['html']):
            question = html.unescape(question)
            translated = localizer.translate(question)
            # Both renderers normalize French non-breaking spaces.
            normalized = ' '.join(translated.split())
            assert normalized in ' '.join(plain.split())
            assert normalized in ' '.join(wiki_pages[page_slug('FAQ', language.code) + '.md'].split())
            assert translated != question or language.code == 'en'
        for topic in ('mesh_editor', 'new_item_studio', 'workflow_overview'):
            assert f'href="topic:{topic}"' in dialog.browser.toHtml()
        dialog.select_section('troubleshooting')
        localizer.apply(dialog)
        plain = dialog.browser.toPlainText()
        for text in (
            'Showing raw stored bytes because the decoded preview path failed.',
            'Decoded preview failed: ...',
            'Readable strings from the first 128.0 KB of binary data:',
            'String scan truncated to keep the preview responsive.',
        ):
            assert text in plain
        for text in (
            'Raw bytes instead of a DDS preview',
            'Open Details for the selected entry.',
            'Copy the complete error line, including the text after the colon.',
            'The scan stops after the first 128 KB to keep the preview responsive. This does not mean that the DDS file itself is truncated.',
        ):
            translated = localizer.translate(text)
            assert translated in plain
            assert translated != text or language.code == 'en'
    finally:
        localizer.shutdown()
        dialog.deleteLater()
        app.processEvents()


def test_every_manual_stays_inside_the_page_budget(wiki_manuals):
    """Fails well before GitHub's limit, while a Help edit still has room to land.

    A manual in a two-byte script reached the limit twice, each time found at publication
    with a few bytes left: every Help sentence costs it about half as much again as
    English. Shorten Help text, or move reference material into a
    linked Wiki file as the Error Code Library does, before this budget is spent.
    """

    from scripts.export_github_wiki import WIKI_PAGE_BUDGET, WIKI_PAGE_LIMIT, manual_sizes

    assert WIKI_PAGE_BUDGET < WIKI_PAGE_LIMIT
    sizes = manual_sizes(wiki_manuals)
    over = {code: size for code, size in sizes.items() if size > WIKI_PAGE_BUDGET}
    assert not over, (
        f"Wiki manuals over the {WIKI_PAGE_BUDGET:,}-byte budget (GitHub cuts pages off "
        f"near {WIKI_PAGE_LIMIT:,}): " + ", ".join(f"{c} {s:,}" for c, s in over.items()))


def test_links_within_a_manual_stay_on_its_page(wiki_manuals):
    from scripts.export_github_wiki import manual_url

    for language in BUILTIN_LANGUAGES:
        manual = wiki_manuals[manual_path(language.code)]
        assert manual_url(language.code) + "#" not in manual
        assert "](#guide-" in manual


def test_error_library_is_linked_and_folded_without_rewording_diagnostics(wiki_manuals):
    from cdmw.ui.shell.error_reference import ERROR_REFERENCE_GROUPS
    from cdmw.ui.shell.error_reference_data import ERROR_REFERENCE, MESSAGE_REFERENCE
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog

    for language in BUILTIN_LANGUAGES:
        manual = wiki_manuals[manual_path(language.code)]
        catalogue = load_builtin_catalog(language.code)["translations"]
        assert '<a id="guide-error-code-library"></a>' in manual
        assert '<a id="errors-archive"></a>\n\n<details>' in manual
        assert catalogue["Error Code Library"] in manual
        assert "jmm" not in manual.casefold()
        for row in ERROR_REFERENCE:
            assert row["code"] in manual
        # GitHub truncates long rendered pages. Every named code stays on the page; its
        # messages and source files are linked Wiki-owned data, one file per group.
        for group in ERROR_REFERENCE_GROUPS:
            assert f'/reference/{language.code}/codes-{group}.txt' in manual
        assert f'/reference/{language.code}/index.json' in manual
        assert '<a id="external_errors"></a>' in manual
        assert '<a id="dds-raw-preview"></a>' in manual
        assert 'Showing raw stored bytes because the decoded preview path failed.' in manual
        assert 'Decoded preview failed: ...' in manual
        assert '0xC0000005' in manual and '0xC0000142' in manual


def test_complete_wiki_assets_preserve_every_message_source_and_translated_remedy(wiki_manuals):
    import hashlib
    import json
    from cdmw.ui.shell.error_reference_data import ERROR_REFERENCE, MESSAGE_REFERENCE, DYNAMIC_REFERENCE
    from cdmw.ui.shell.error_reference_guidance import RECOVERY_GUIDANCE, MESSAGE_AREAS
    from cdmw.ui.localization_catalogs_v2 import load_builtin_catalog
    from cdmw.ui.shell.error_reference import ERROR_REFERENCE_GROUPS

    assets = build_reference_assets()
    # Per language: the JSON index, one file per message area, one per code group and the recovery steps.
    assert len(assets) == 13 * (2 + len(MESSAGE_AREAS) + len(ERROR_REFERENCE_GROUPS))
    assert not any(path.endswith('.md') for path in assets)
    for language in BUILTIN_LANGUAGES:
        for group in ERROR_REFERENCE_GROUPS:
            # What left the manual page is all here: every code, message and source file.
            text = assets[f'reference/{language.code}/codes-{group}.txt']
            quoted = {match[1].strip() for match in re.findall(r'(`+)(.*?)\1', text, re.DOTALL)}
            for row in ERROR_REFERENCE:
                if row['group'] != group:
                    continue
                assert row['code'] in quoted
                assert set(row['messages']) <= quoted
                for source in row['sources']:
                    assert f'/blob/main/{source})' in text
    from cdmw.ui.shell.error_reference import CODE_GUIDANCE
    for language in BUILTIN_LANGUAGES:
        catalogue = load_builtin_catalog(language.code)['translations']
        manual = wiki_manuals[manual_path(language.code)]
        # Each code's explanation left the page for its group's file, in the manual's language.
        for row in ERROR_REFERENCE:
            if row['code'] in CODE_GUIDANCE:
                explanation = catalogue[CODE_GUIDANCE[row['code']]]
                assert explanation in assets[f"reference/{language.code}/codes-{row['group']}.txt"]
                assert explanation not in manual
        recovery = assets[f'reference/{language.code}/recovery.txt']
        assert f'/reference/{language.code}/recovery.txt' in manual
        for title, remedy in RECOVERY_GUIDANCE.values():
            assert catalogue[title] in recovery and catalogue[remedy] in recovery
    for language in BUILTIN_LANGUAGES:
        raw = assets[f'reference/{language.code}/index.json']
        reference = json.loads(raw)
        digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        assert f'/reference/{language.code}/index.json#sha256={digest}' in wiki_manuals[manual_path(language.code)]
        assert reference['messages'] == MESSAGE_REFERENCE
        for message in ('Showing raw stored bytes because the decoded preview path failed.',
                        'Decoded preview failed: {exc}', 'String scan truncated to keep the preview responsive.'):
            row = next(row for row in reference['messages'] if row['message'] == message)
            assert row['recovery'] == 'preview'
        assert reference['dynamic_sources'] == DYNAMIC_REFERENCE
        assert {row['code'] for row in reference['codes']} == {row['code'] for row in ERROR_REFERENCE}
        catalogue = load_builtin_catalog(language.code)['translations']
        for key, (title, remedy) in RECOVERY_GUIDANCE.items():
            assert reference['recovery_guidance'][key] == {'title': catalogue[title], 'explanation': catalogue[remedy]}
        for area in MESSAGE_AREAS:
            filename = f'reference/{language.code}/{area}.txt'
            assert '/' + filename in wiki_manuals[manual_path(language.code)]
            quoted = {match[1].strip() for match in re.findall(r'(`+)(.*?)\1', assets[filename], re.DOTALL)}
            assert {row['message'] for row in MESSAGE_REFERENCE if row['area'] == area} <= quoted


def test_every_help_topic_the_app_opens_lands_on_its_section_of_the_manual(wiki_manuals):
    """Help > Documentation and each tool's Help link open documentation_url(); the anchor must exist."""

    from cdmw.ui.shell.about_documentation_en import AboutDocumentationEnglishMixin
    from cdmw.ui.shell.wiki_links import documentation_url

    builder = AboutDocumentationEnglishMixin()
    builder.settings_file_path = "CrimsonDesertModWorkbench.cfg"
    builder.archive = type("DocumentationArchive", (), {"archive_cache_root": "workspace/cache"})()
    topics = [section["id"] for section in builder._build_about_sections()]
    for language in BUILTIN_LANGUAGES:
        manual = wiki_manuals[manual_path(language.code)]
        anchors = set(re.findall(r'<a id="([^"]+)"></a>', manual))
        assert unquote(documentation_url(language.code)[len(WIKI):]) == manual_slug(language.code)
        missing = [topic for topic in topics
                   if documentation_url(language.code, topic).partition("#")[2] not in anchors]
        assert missing == [], (language.code, missing)
