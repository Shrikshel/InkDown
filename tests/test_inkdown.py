"""Unit and integration tests for InkDown."""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from inkdown.frontmatter import parse_frontmatter, render_meta_banner
from inkdown.markdown_ext import (
    SHORT_CODE_MAX_LINES,
    extract_title,
    render_markdown,
    render_toc,
)
from inkdown.cli import (
    build_css,
    build_parser,
    convert_source,
    load_config,
    main,
    parse_margins,
    resolve_jobs,
)
from inkdown.git_utils import build_unified_diff, inspect_git_repo
from inkdown.themes import PALETTES
from inkdown.web import (
    create_server,
    disk_access_enabled,
    get_default_workspace,
    import_opened_documents,
    load_initial_documents,
    render_api_payload,
)


class FrontmatterTests(unittest.TestCase):
    def test_parse_frontmatter_types_and_body(self):
        src = (
            "---\n"
            'title: "Java Guide"\n'
            "author: [Alice, Bob]\n"
            "toc: true\n"
            "toc_depth: 2\n"
            "columns: 2\n"
            "tags:\n"
            "  - java\n"
            "  - pdf\n"
            "---\n"
            "# Body Heading\n"
        )
        meta, body = parse_frontmatter(src)
        self.assertEqual(meta["title"], "Java Guide")
        self.assertEqual(meta["author"], ["Alice", "Bob"])
        self.assertIs(meta["toc"], True)
        self.assertEqual(meta["toc_depth"], 2)
        self.assertEqual(meta["columns"], 2)
        self.assertEqual(meta["tags"], ["java", "pdf"])
        self.assertEqual(body, "# Body Heading\n")

    def test_non_leading_hr_is_not_treated_as_frontmatter(self):
        src = "# Title\n\n---\n\nText\n"
        meta, body = parse_frontmatter(src)
        self.assertEqual(meta, {})
        self.assertEqual(body, src)

    def test_render_meta_banner_escapes_html(self):
        banner = render_meta_banner({"subtitle": "A < B", "author": "Jane", "date": "2026-12-09"})
        self.assertIn("A &lt; B", banner)
        self.assertIn('<span class="doc-author">Jane</span> · <span class="doc-date">2026-12-09</span>', banner)


class RenderMarkdownTests(unittest.TestCase):
    def test_fenced_code_has_no_nested_pre(self):
        html_out, _, _ = render_markdown("```python\nprint('hi')\n```\n")
        self.assertEqual(html_out.count("<pre"), 1)
        self.assertIn("code-frame-short", html_out)
        self.assertIn('<pre class="highlight"><code>', html_out)
        self.assertIn("<span", html_out)

    def test_long_code_block_omits_short_class(self):
        lines = "\n".join(f"x_{i} = {i}" for i in range(SHORT_CODE_MAX_LINES + 5))
        html_out, _, _ = render_markdown(f"```python\n{lines}\n```\n")
        self.assertIn('<div class="code-frame">', html_out)
        self.assertNotIn("code-frame-short", html_out)

    def test_line_numbers_wrap_each_line_without_extra_newlines(self):
        html_out, _, _ = render_markdown("```python\na = 1\n\nb = 2\n```\n", line_numbers=True)
        self.assertIn("has-line-numbers", html_out)
        self.assertEqual(html_out.count('class="code-line"'), 3)
        self.assertIn("&#8203;", html_out)
        self.assertNotIn('</span>\n<span class="code-line">', html_out)

    def test_unlabeled_fence_defaults_to_plain_text(self):
        html_out, _, _ = render_markdown("```\ndef not_python():\n    pass\n```\n")
        self.assertIn('<div class="code-label">text</div>', html_out)
        self.assertNotIn('class="k"', html_out)

    def test_unknown_fence_language_escapes_label_and_falls_back(self):
        html_out, _, _ = render_markdown("```<badlang>\nhello\n```\n")
        self.assertIn("&lt;badlang&gt;", html_out)
        self.assertIn("hello", html_out)

    def test_gfm_callouts_footnotes_deflist_and_sub_sup(self):
        md = (
            "> [!WARNING] Watch Out\n"
            "> Careful here.\n\n"
            "!!! note Custom Note\n"
            "    Body text\n\n"
            "Term\n:   Definition\n\n"
            "H~2~O and x^2^ with ref[^1].\n\n"
            "[^1]: Footnote text\n"
        )
        html_out, _, stats = render_markdown(md)
        self.assertIn('<div class="admonition warning">', html_out)
        self.assertIn('<p class="admonition-title">Watch Out</p>', html_out)
        self.assertIn('<div class="admonition note">', html_out)
        self.assertIn("<dl>", html_out)
        self.assertIn("<sub>2</sub>", html_out)
        self.assertIn("<sup>2</sup>", html_out)
        self.assertIn('class="footnotes"', html_out)
        self.assertGreater(stats.words, 5)

    def test_toc_anchors_and_depth_filtering(self):
        md = "# Top\n\n## Sub\n\n## Sub\n\n#### Deep\n"
        html_out, entries, stats = render_markdown(md)
        self.assertEqual([e.slug for e in entries], ["top", "sub", "sub-1", "deep"])
        self.assertEqual(stats.headings, 4)
        self.assertIn('id="sub-1"', html_out)
        toc_html = render_toc(entries, max_depth=2)
        self.assertIn('href="#top"', toc_html)
        self.assertIn('href="#sub-1"', toc_html)
        self.assertNotIn('href="#deep"', toc_html)

    def test_relative_image_rewriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_dir = Path(tmp) / "sub"
            img_dir.mkdir()
            html_out, _, _ = render_markdown(
                "![diagram](img/pic.png) ![remote](https://example.com/a.png)",
                rewrite_image_base=img_dir,
            )
            expected_uri = (img_dir / "img" / "pic.png").resolve().as_uri()
            self.assertIn(expected_uri, html_out)
            self.assertIn("https://example.com/a.png", html_out)


class TitleAndCssTests(unittest.TestCase):
    def test_extract_title_ignores_hash_comments_in_code_blocks(self):
        md = "```bash\n# Not a heading\necho hi\n```\n\nIntro paragraph.\n\n# Real `Title` Here\n"
        self.assertEqual(extract_title(md, "fallback"), "Real Title Here")

    def test_extract_title_falls_back_when_missing_h1(self):
        self.assertEqual(extract_title("## Subtitle only\n\nText.", "my doc"), "my doc")

    def test_build_css_supports_duplex_landscape_columns_and_fonts(self):
        css = build_css(
            PALETTES["ocean"],
            layout="compact",
            paper="Letter",
            page_numbers=True,
            header=True,
            title='Doc "Title"',
            no_tint=True,
            chapter_label=True,
            section_label=True,
            custom_theme_css=":root { --accent: #123456; }",
            duplex=True,
            landscape=True,
            columns=2,
            font="Inter",
            mono_font="JetBrains Mono",
        )
        self.assertIn("size: Letter landscape;", css)
        self.assertIn("@page :left", css)
        self.assertIn("@page :right", css)
        self.assertIn("--columns: 2;", css)
        self.assertIn('"Inter", Ubuntu', css)
        self.assertIn('"JetBrains Mono", \'Ubuntu Mono\'', css)
        self.assertIn(".no-tint tr:nth-child(even) td", css)
        self.assertIn(".light-code .code-frame", css)
        self.assertIn(":root { --accent: #123456; }", css)

    def test_build_css_punch_mark_single_and_duplex(self):
        single = build_css(PALETTES["ocean"], "compact", "A4", True, False, "Title", punch_mark=True)
        self.assertIn("data:image/svg+xml,", single)
        self.assertIn("background-position: left -19mm center;", single)

        duplex = build_css(PALETTES["ocean"], "compact", "A4", True, False, "Title", duplex=True, punch_mark=True)
        self.assertIn("background-position: left -25mm center;", duplex)
        self.assertIn("background-position: right -25mm center;", duplex)

    def test_build_css_centered_vertical_margin_labels(self):
        css = build_css(
            PALETTES["ocean"],
            "compact",
            "A4",
            True,
            False,
            "Title",
            chapter_label=True,
            section_label=True,
            duplex=True,
        )
        self.assertIn("width: 160mm; transform: translateX(70.5mm) rotate(-90deg);", css)
        self.assertIn("width: 160mm; transform: translateX(-70.5mm) rotate(90deg);", css)
        self.assertIn("transform: translateX(67.5mm) rotate(-90deg);", css)
        self.assertIn("transform: translateX(-67.5mm) rotate(90deg);", css)

    def test_build_css_multicolumn_minimizes_side_margins(self):
        single_col = build_css(PALETTES["ocean"], "compact", "A4", True, False, "Title", columns=1)
        multi_col = build_css(PALETTES["ocean"], "compact", "A4", True, False, "Title", columns=2)
        self.assertIn("margin: 12mm 19mm 14mm 19mm;", single_col)
        self.assertIn("margin: 12mm 6mm 14mm 6mm;", multi_col)

    def test_multicolumn_flows_past_hr_without_spanning(self):
        from weasyprint import CSS, HTML

        css = build_css(PALETTES["ocean"], "compact", "A4", True, False, "Title", columns=2)
        self.assertIn("column-fill: auto;", css)
        self.assertNotIn(".document.has-columns hr", css)

        html_doc = (
            '<!doctype html><html><body><main class="document has-columns">'
            "<h1>Title</h1><p>First block.</p><hr><p>Second block.</p>"
            "</main></body></html>"
        )
        rendered = HTML(string=html_doc).render(stylesheets=[CSS(string=css)])
        boxes: list[tuple[str, float, float]] = []

        def collect(box):
            tag = getattr(box, "element_tag", None)
            if type(box).__name__ == "BlockBox" and tag in {"h1", "hr", "p"}:
                boxes.append((tag, float(box.position_x), float(box.width)))
            for child in getattr(box, "children", ()):
                collect(child)

        collect(rendered.pages[0]._page_box)
        by_tag = {tag: [] for tag in ("h1", "hr", "p")}
        for tag, x, w in boxes:
            by_tag[tag].append((x, w))

        self.assertGreater(by_tag["h1"][0][1], by_tag["hr"][0][1] * 1.5)
        self.assertAlmostEqual(by_tag["hr"][0][1], by_tag["p"][0][1], places=1)
        self.assertAlmostEqual(by_tag["p"][0][0], by_tag["p"][1][0], places=1)

    def test_parse_margins_and_build_css_override(self):
        self.assertEqual(parse_margins("10"), (10.0, 10.0, 10.0, 10.0))
        self.assertEqual(parse_margins("10mm, 6mm"), (10.0, 6.0, 10.0, 6.0))
        self.assertEqual(parse_margins("8 5 10"), (8.0, 5.0, 10.0, 5.0))
        self.assertEqual(parse_margins([12, 4, 14, 4]), (12.0, 4.0, 14.0, 4.0))
        with self.assertRaises(ValueError):
            parse_margins("-5")
        with self.assertRaises(ValueError):
            parse_margins("1 2 3 4 5")

        css = build_css(
            PALETTES["ocean"],
            "compact",
            "A5",
            True,
            False,
            "Title",
            columns=2,
            margins="9, 4, 11, 4",
            duplex=True,
        )
        self.assertIn("margin: 9mm 4mm 11mm 4mm;", css)
        self.assertIn("margin: 9mm 4mm 11mm 10mm;", css)

    def test_build_css_rejects_invalid_paper_or_font(self):
        with self.assertRaises(ValueError):
            build_css(PALETTES["nord"], "compact", "A4; body { display:none }", True, False, "Title")
        with self.assertRaises(ValueError):
            build_css(PALETTES["nord"], "compact", "A4", True, False, "Title", font="Arial; }")


class CliResolutionAndConfigTests(unittest.TestCase):
    def test_resolve_jobs_single_file_and_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "docs"
            docs.mkdir()
            (docs / "a.md").write_text("# A\n", encoding="utf-8")
            (docs / "b.md").write_text("# B\n", encoding="utf-8")

            merged_jobs = resolve_jobs([str(docs)], str(root / "book.pdf"), recursive=False, merge=True)
            self.assertEqual(len(merged_jobs), 2)
            self.assertEqual(merged_jobs[0].output_path, (root / "book.pdf").resolve())
            self.assertEqual(merged_jobs[1].output_path, (root / "book.pdf").resolve())

            html_jobs = resolve_jobs([str(docs / "a.md")], None, recursive=False, html_mode=True)
            self.assertEqual(html_jobs[0].output_path, (docs / "a.html").resolve())

    def test_resolve_jobs_stdin_rules(self):
        with self.assertRaises(ValueError):
            resolve_jobs(["-"], None, recursive=False)
        with self.assertRaises(ValueError):
            resolve_jobs(["-"], "-", recursive=False, merge=True)
        jobs = resolve_jobs(["-"], "-", recursive=False)
        self.assertIsNone(jobs[0].source_path)
        self.assertIsNone(jobs[0].output_path)

    def test_load_config_filters_unknown_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text('theme = "nord"\ntoc = true\nunknown_key = 42\n', encoding="utf-8")
            loaded = load_config(cfg)
            self.assertEqual(loaded, {"theme": "nord", "toc": True})


class EndToEndFeaturesTests(unittest.TestCase):
    def _parse(self, *cli_args: str):
        return build_parser().parse_args(list(cli_args))

    def test_odd_page_notes_fill_vs_no_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_with_notes = Path(tmp) / "with_notes.pdf"
            out_no_notes = Path(tmp) / "no_notes.pdf"

            res_notes = convert_source(
                "# Short Doc\n\nHello world.\n",
                base_url=tmp,
                fallback_title="Short Doc",
                output_path=out_with_notes,
                args=self._parse("dummy.md", "--theme", "ocean"),
            )
            res_plain = convert_source(
                "# Short Doc\n\nHello world.\n",
                base_url=tmp,
                fallback_title="Short Doc",
                output_path=out_no_notes,
                args=self._parse("dummy.md", "--theme", "ocean", "--no-notes", "--no-stamp"),
            )

            self.assertEqual(res_notes.theme_name, "Ocean")
            self.assertEqual(res_notes.pages, 2)
            self.assertEqual(res_plain.pages, 1)
            self.assertTrue(out_with_notes.read_bytes().startswith(b"%PDF-"))

    def test_even_page_with_unused_space_fills_remaining_notes_without_adding_page(self):
        from inkdown import cli as mod

        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "even_notes.pdf"
            calls: list[tuple[int, str]] = []
            orig = mod._content_with_notes

            def spy(content: str, line_count: int, notes_style: str = "ruled") -> str:
                calls.append((line_count, notes_style))
                return orig(content, line_count, notes_style)

            with patch("inkdown.cli._content_with_notes", side_effect=spy):
                res = convert_source(
                    "# Chapter One\n\nShort intro.\n\n# Chapter Two\n\nShort second page.\n",
                    base_url=tmp,
                    fallback_title="Even Doc",
                    output_path=out_pdf,
                    args=self._parse("dummy.md", "--theme", "ocean", "--notes-style", "dots"),
                )

            self.assertEqual(res.pages, 2)
            self.assertGreater(calls[-1][0], 10)
            self.assertEqual(calls[-1][1], "dots")
            self.assertTrue(out_pdf.read_bytes().startswith(b"%PDF-"))

    def test_frontmatter_applies_unless_overridden_by_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "doc.md"
            html_path = Path(tmp) / "doc.html"
            md_path.write_text(
                "---\n"
                "theme: dracula\n"
                "toc: true\n"
                "light_code: true\n"
                "subtitle: Sub\n"
                "---\n"
                "# Title\n\n## Section\n\n```python\nx = 1\n```\n",
                encoding="utf-8",
            )
            code = main([str(md_path), "--html", "--theme", "nord", "--no-config", "-q"])
            self.assertEqual(code, 0)
            out = html_path.read_text(encoding="utf-8")
            self.assertIn("light-code", out)
            self.assertIn('class="toc"', out)
            self.assertIn("Theme: Nord.", out)
            self.assertIn("Sub", out)

    def test_merge_multiple_files_with_toc_and_footnotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "01.md"
            f2 = root / "02.md"
            out_pdf = root / "packet.pdf"
            f1.write_text("# Chapter One\n\nFirst[^1]\n\n[^1]: Note 1\n", encoding="utf-8")
            f2.write_text("# Chapter Two\n\nSecond[^1]\n\n[^1]: Note 2\n", encoding="utf-8")

            code = main(
                [
                    str(f1),
                    str(f2),
                    "--merge",
                    "--toc",
                    "--duplex",
                    "--theme",
                    "ocean",
                    "--no-notes",
                    "--no-config",
                    "-q",
                    "-o",
                    str(out_pdf),
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue(out_pdf.read_bytes().startswith(b"%PDF-"))

    def test_punch_mark_renders_vector_tick_in_pdf(self):
        import re
        import zlib

        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "punch.md"
            pdf_path = Path(tmp) / "punch.pdf"
            md_path.write_text("---\npunch_mark: true\n---\n# Sheet\n\nPunch aligned.\n", encoding="utf-8")
            code = main([str(md_path), "--theme", "ocean", "--no-notes", "--no-config", "-q"])
            self.assertEqual(code, 0)
            pdf_bytes = pdf_path.read_bytes()
            streams = []
            for m in re.finditer(b"stream\n(.*?)\nendstream", pdf_bytes, re.DOTALL):
                try:
                    streams.append(zlib.decompress(m.group(1)).decode("latin1"))
                except Exception:
                    pass
            self.assertTrue(any("15.78" in s for s in streams))

    def test_dry_run_and_stats_do_not_write_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "sample.md"
            pdf_path = Path(tmp) / "sample.pdf"
            md_path.write_text("# Hello\n\nSome words here.\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main([str(md_path), "--dry-run", "--stats", "--theme", "nord", "--no-notes", "--no-config"])
            self.assertEqual(code, 0)
            self.assertFalse(pdf_path.exists())
            self.assertIn("Stats:", buf.getvalue())
            self.assertIn("Verified (dry-run)", buf.getvalue())

    def test_watch_rebuilds_on_change_and_stops_on_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "watch.md"
            html_path = Path(tmp) / "watch.html"
            md_path.write_text("# V1\n", encoding="utf-8")

            calls = 0

            def fake_sleep(_seconds: float) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    md_path.write_text("# V2\n", encoding="utf-8")
                    return
                raise KeyboardInterrupt()

            with patch("inkdown.cli.time.sleep", side_effect=fake_sleep):
                code = main([str(md_path), "--watch", "--html", "--theme", "nord", "--no-config", "-q"])

            self.assertEqual(code, 0)
            self.assertIn("V2", html_path.read_text(encoding="utf-8"))

    def test_stdin_to_stdout_produces_valid_pdf_bytes(self):
        fake_stdin = io.StringIO("# Piped\n\nBody text.\n")
        fake_stdout_buf = io.BytesIO()
        fake_stdout = io.TextIOWrapper(fake_stdout_buf)
        with patch("sys.stdin", fake_stdin), patch("sys.stdout", fake_stdout):
            exit_code = main(["-", "-o", "-", "--theme", "nord", "--no-notes", "--no-stamp", "--no-config"])
            fake_stdout.flush()
            pdf_bytes = fake_stdout_buf.getvalue()

        self.assertEqual(exit_code, 0)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

    def test_no_tint_and_light_code_are_default_with_tint_and_dark_code_opt_in(self):
        defaults = build_parser().parse_args(["doc.md"])
        self.assertTrue(defaults.no_tint)
        self.assertTrue(defaults.light_code)

        opted_in = build_parser().parse_args(["doc.md", "--tint", "--dark-code"])
        self.assertFalse(opted_in.no_tint)
        self.assertFalse(opted_in.light_code)

        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "defaults.md"
            html_path = Path(tmp) / "defaults.html"
            md_path.write_text("# Hi\n\n```python\nx = 1\n```\n", encoding="utf-8")

            self.assertEqual(main([str(md_path), "--html", "--theme", "ocean", "--no-config", "-q"]), 0)
            html_default = html_path.read_text(encoding="utf-8")
            self.assertIn('class="no-tint light-code"', html_default)

            self.assertEqual(main([str(md_path), "--html", "--theme", "ocean", "--tint", "--dark-code", "--no-config", "-q"]), 0)
            html_tinted = html_path.read_text(encoding="utf-8")
            html_open_tag = html_tinted.split("<head>")[0]
            self.assertNotIn("no-tint", html_open_tag)
            self.assertNotIn("light-code", html_open_tag)


class WebUiTests(unittest.TestCase):
    def test_render_api_payload_pdf_and_html_and_merge(self):
        payload = {
            "documents": [
                {"name": "one.md", "content": "# Part One\n\nFirst body.", "base_url": "."},
                {"name": "two.md", "content": "# Part Two\n\nSecond body.", "base_url": "."},
            ],
            "merge": True,
            "format": "pdf",
            "fast_draft": True,
            "options": {"theme": "ocean", "toc": True, "punch_mark": True, "duplex": True},
            "explicit_options": ["theme", "toc", "punch_mark", "duplex"],
        }
        pdf_bytes, headers = render_api_payload(payload)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertEqual(headers["Content-Type"], "application/pdf")
        self.assertEqual(headers["X-Theme"], "Ocean")
        self.assertGreaterEqual(int(headers["X-Pages"]), 2)

        html_payload = dict(payload, format="html", merge=False, active_index=1)
        html_bytes, html_headers = render_api_payload(html_payload)
        self.assertEqual(html_headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("Part Two", html_bytes.decode("utf-8"))

    def test_render_api_payload_multicolumn_with_trailing_notes(self):
        from inkdown.web import SAMPLE_MARKDOWN

        for cols in (2, 3, 4):
            pdf_bytes, headers = render_api_payload(
                {
                    "documents": [{"name": "welcome.md", "content": SAMPLE_MARKDOWN, "base_url": "."}],
                    "format": "pdf",
                    "fast_draft": False,
                    "options": {"theme": "ocean", "columns": cols},
                }
            )
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
            self.assertGreaterEqual(int(headers["X-Pages"]), 1)

    def test_render_api_payload_rejects_invalid_options(self):
        with self.assertRaises(ValueError):
            render_api_payload({"documents": [{"name": "a.md", "content": "# Hi"}], "options": {"theme": "nope"}})
        with self.assertRaises(ValueError):
            render_api_payload({"documents": [{"name": "a.md", "content": "# Hi"}], "options": {"margins": "bad"}})
        with self.assertRaises(ValueError):
            render_api_payload({"documents": [], "options": {}})

    def test_live_http_server_serves_ui_init_and_render(self):
        import json
        import threading
        import urllib.error
        import urllib.request

        args = build_parser().parse_args(["--ui", "--theme", "nord", "--no-open"])
        server = create_server("127.0.0.1", 0, args, {"theme"})
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                self.assertEqual(resp.status, 200)
                page_html = resp.read().decode("utf-8")
                self.assertIn("InkDown Studio", page_html)
                self.assertIn('href="/studio.css"', page_html)
                self.assertIn('src="/app.js"', page_html)
                self.assertIn('name="quick-render"', page_html)
                self.assertIn('id="btn-generate-big"', page_html)
                self.assertIn('id="preview-loader"', page_html)
                self.assertIn('id="sync-pill"', page_html)
                self.assertIn('data-opt-tab="theme"', page_html)
                self.assertIn('id="btn-open-folder"', page_html)
                self.assertIn('id="btn-open-path"', page_html)
                self.assertIn('id="btn-save-original"', page_html)
                self.assertIn('id="opt-header-right"', page_html)
                self.assertIn('id="btn-copy-cli"', page_html)
                self.assertIn('id="mobile-nav"', page_html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/studio.css") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(".preview-frame.is-active", resp.read().decode("utf-8"))

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js") as resp:
                self.assertEqual(resp.status, 200)
                app_js = resp.read().decode("utf-8")
                self.assertIn("swapToBackFrame", app_js)
                self.assertIn("renderTwoStagePreview", app_js)
                self.assertIn("fastDraft: false", app_js)
                self.assertIn("--header-right", app_js)
                self.assertIn("persistUiState", app_js)
                self.assertIn("--no-tint", app_js)
                self.assertIn("--light-code", app_js)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/init") as resp:
                init_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(init_data["themes"]), 16)
                self.assertEqual(init_data["defaults"]["theme"], "nord")

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/render",
                data=json.dumps(
                    {
                        "documents": [{"name": "live.md", "content": "# Live\n\nTest.", "base_url": "."}],
                        "format": "pdf",
                        "fast_draft": True,
                        "options": {"theme": "ocean"},
                        "explicit_options": ["theme"],
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers["X-Theme"], "Ocean")
                self.assertTrue(resp.read().startswith(b"%PDF-"))

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/render",
                data=b'{"documents": []}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_cwd_autoload_and_sample_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = build_parser().parse_args(["--ui", "--no-open"])
            with patch("pathlib.Path.cwd", return_value=root):
                docs_empty, _ = load_initial_documents(args)
                self.assertEqual(docs_empty[0]["name"], "welcome.md")
                self.assertIsNone(docs_empty[0]["source_path"])

                (root / "01.md").write_text("# First\n", encoding="utf-8")
                (root / ".hidden.md").write_text("# Hidden\n", encoding="utf-8")
                docs_loaded, loaded_dir = load_initial_documents(args)
                self.assertEqual(loaded_dir, str(root.resolve()))
                self.assertEqual([d["name"] for d in docs_loaded], ["01.md"])
                self.assertEqual(docs_loaded[0]["original_content"], "# First\n")

    def test_open_dir_diff_and_confirmed_save_only(self):
        import json
        import threading
        import urllib.error
        import urllib.request

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            f1 = root / "a.md"
            f2 = sub / "b.md"
            outside = root / "outside.md"
            f1.write_text("# Original A\n", encoding="utf-8")
            f2.write_text("# Original B\n", encoding="utf-8")
            outside.write_text("# Outside\n", encoding="utf-8")

            args = build_parser().parse_args([str(f1), "--ui", "--no-open"])
            server = create_server("127.0.0.1", 0, args, set())
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def post_json(endpoint: str, data: dict):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{endpoint}",
                        data=json.dumps(data).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))

                # 1. Open directory recursively -> loads copies, registers allowed paths
                status, dir_data = post_json("/api/open-dir", {"path": str(root), "recursive": True})
                self.assertEqual(status, 200)
                self.assertEqual({d["rel_path"] for d in dir_data["documents"]}, {"a.md", "outside.md", str(Path("sub/b.md"))})

                # 2. Diff shows changes without modifying disk
                _, diff_data = post_json("/api/diff", {"source_path": str(f1), "content": "# Modified A\n"})
                self.assertIn("-# Original A", diff_data["diff"])
                self.assertIn("+# Modified A", diff_data["diff"])
                self.assertEqual(f1.read_text(encoding="utf-8"), "# Original A\n")

                # 3. Save without confirm=true is rejected
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    post_json("/api/save", {"source_path": str(f1), "content": "# Modified A\n", "confirm": False})
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
                self.assertEqual(f1.read_text(encoding="utf-8"), "# Original A\n")

                # 4. Save with confirm=true writes cleanly
                _, save_data = post_json("/api/save", {"source_path": str(f1), "content": "# Modified A\n", "confirm": True})
                self.assertTrue(save_data["saved"])
                self.assertEqual(f1.read_text(encoding="utf-8"), "# Modified A\n")
            finally:
                server.shutdown()
                server.server_close()

    def test_git_helpers_handle_non_repo_and_diff(self):
        diff = build_unified_diff("line1\n", "line2\n", "doc.md")
        self.assertIn("-line1", diff)
        self.assertIn("+line2", diff)
        with tempfile.TemporaryDirectory() as tmp:
            info = inspect_git_repo(Path(tmp))
            self.assertFalse(info["is_repo"])

    def test_aborted_client_connection_does_not_log_broken_pipe(self):
        import json
        import socket
        import threading
        import time

        args = build_parser().parse_args(["--ui", "--theme", "nord", "--no-open"])
        server = create_server("127.0.0.1", 0, args, {"theme"})
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stderr_buf = io.StringIO()
        try:
            body = json.dumps(
                {
                    "documents": [{"name": "abort.md", "content": "# Abort\n\nTest.", "base_url": "."}],
                    "format": "pdf",
                    "options": {"theme": "ocean"},
                }
            ).encode("utf-8")
            with patch("sys.stderr", stderr_buf):
                sock = socket.create_connection(("127.0.0.1", port))
                sock.sendall(
                    (
                        f"POST /api/render HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        f"Content-Type: application/json\r\n"
                        f"Content-Length: {len(body)}\r\n\r\n"
                    ).encode("ascii")
                    + body
                )
                sock.close()
                time.sleep(0.4)
            self.assertEqual(stderr_buf.getvalue(), "")
        finally:
            server.shutdown()
            server.server_close()

    def test_workspace_env_defaults_and_disk_access_flag(self):
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("INKDOWN_ALLOW_DISK", None)
            self.assertTrue(disk_access_enabled("127.0.0.1"))
            self.assertFalse(disk_access_enabled("0.0.0.0"))
            self.assertTrue(disk_access_enabled("0.0.0.0", allow_disk=True))

        with patch.dict("os.environ", {"INKDOWN_ALLOW_DISK": "1"}):
            self.assertTrue(disk_access_enabled("0.0.0.0"))

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "hello.md").write_text("# Hello Workspace\n", encoding="utf-8")
            with patch.dict("os.environ", {"INKDOWN_WORKSPACE": str(ws)}):
                self.assertEqual(get_default_workspace(), ws.resolve())
                args = build_parser().parse_args(["--ui", "--no-open"])
                docs, initial_dir = load_initial_documents(args)
                self.assertEqual(initial_dir, str(ws.resolve()))
                self.assertEqual([d["name"] for d in docs], ["hello.md"])

        with tempfile.TemporaryDirectory() as tmp:
            from inkdown.web import get_temp_bind_dir

            xdg = Path(tmp) / "xdg"
            with patch.dict("os.environ", {"XDG_DATA_HOME": str(xdg)}, clear=False):
                import os

                os.environ.pop("INKDOWN_TEMP_DIR", None)
                default_uploads = get_temp_bind_dir()
                self.assertIsNotNone(default_uploads)
                self.assertTrue(default_uploads.is_dir())

            with patch.dict("os.environ", {"INKDOWN_TEMP_DIR": ""}):
                self.assertIsNone(get_temp_bind_dir())

    def test_import_opened_documents_sanitizes_paths_and_materializes_in_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            docs, batch_dir = import_opened_documents(
                [
                    {
                        "name": "intro.md",
                        "rel_path": "notes/../../notes/sub/intro.md",
                        "content": "# Intro\n",
                    },
                    {
                        "name": "root.md",
                        "rel_path": "notes/root.md",
                        "content": "# Root\n",
                    },
                ],
                temp_root,
                batch_name="notes",
            )
            self.assertEqual(batch_dir.parent, temp_root.resolve())
            self.assertEqual(batch_dir.name, "notes")
            rel_paths = [d["rel_path"] for d in docs]
            self.assertEqual(rel_paths, [str(Path("notes/sub/intro.md")), "root.md"])
            for doc in docs:
                saved = Path(doc["source_path"])
                self.assertTrue(saved.is_file())
                self.assertTrue(saved.resolve().is_relative_to(batch_dir))

    def test_workspace_import_api_endpoints(self):
        import json
        import threading
        import urllib.error
        import urllib.request

        # Without INKDOWN_TEMP_DIR, /api/workspace/import returns 403
        with patch.dict("os.environ", {"INKDOWN_TEMP_DIR": ""}):
            args = build_parser().parse_args(["--ui", "--no-open"])
            server = create_server("127.0.0.1", 0, args, set())
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/workspace/import",
                    data=json.dumps({"files": [{"name": "a.md", "content": "# A\n"}]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()
            finally:
                server.shutdown()
                server.server_close()

        # With INKDOWN_TEMP_DIR + INKDOWN_WORKSPACE + INKDOWN_ALLOW_DISK=1 even on 0.0.0.0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_dir = root / "workspace"
            tmp_dir = root / "tmpbind"
            ws_dir.mkdir()
            (ws_dir / "ws.md").write_text("# WS\n", encoding="utf-8")

            with patch.dict(
                "os.environ",
                {
                    "INKDOWN_WORKSPACE": str(ws_dir),
                    "INKDOWN_TEMP_DIR": str(tmp_dir),
                    "INKDOWN_ALLOW_DISK": "1",
                },
            ):
                args = build_parser().parse_args(["--ui", "--no-open", "--host", "0.0.0.0"])
                server = create_server("0.0.0.0", 0, args, set())
                port = server.server_address[1]
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/init") as resp:
                        init_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(init_data["temp_dir_active"])
                    self.assertEqual(init_data["temp_dir"], str(tmp_dir.resolve()))
                    self.assertTrue(init_data["loopback"])

                    def post_json(path: str, payload: dict):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))

                    status, imported = post_json(
                        "/api/workspace/import",
                        {
                            "batch_name": "folder",
                            "files": [
                                {"name": "a.md", "rel_path": "folder/sub/a.md", "content": "# Original\n"},
                            ],
                        },
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(imported["counts"], {"added": 1, "updated": 0, "unchanged": 0})
                    doc = imported["documents"][0]
                    src_path = Path(doc["source_path"])
                    self.assertTrue(src_path.is_file())
                    self.assertTrue(src_path.resolve().is_relative_to(tmp_dir.resolve()))
                    self.assertEqual(doc["rel_path"], str(Path("sub/a.md")))
                    self.assertEqual(len(doc["checksum"]), 64)

                    _, reimported = post_json(
                        "/api/workspace/import",
                        {
                            "batch_name": "folder",
                            "files": [
                                {"name": "a.md", "rel_path": "folder/sub/a.md", "content": "# Original\n"},
                            ],
                        },
                    )
                    self.assertEqual(reimported["counts"], {"added": 0, "updated": 0, "unchanged": 1})

                    _, diff_data = post_json("/api/diff", {"source_path": str(src_path), "content": "# Edited\n"})
                    self.assertIn("+# Edited", diff_data["diff"])

                    _, save_data = post_json(
                        "/api/save",
                        {"source_path": str(src_path), "content": "# Edited\n", "confirm": True},
                    )
                    self.assertTrue(save_data["saved"])
                    self.assertEqual(src_path.read_text(encoding="utf-8"), "# Edited\n")

                    status, open_ws = post_json("/api/open-dir", {"path": "", "recursive": False})
                    self.assertEqual(status, 200)
                    self.assertEqual([d["name"] for d in open_ws["documents"]], ["ws.md"])
                finally:
                    server.shutdown()
                    server.server_close()

    def test_cli_prog_name_supports_inkdown_and_id_aliases(self):
        with patch("sys.argv", ["/usr/local/bin/id", "--help"]):
            self.assertEqual(build_parser().prog, "id")
        with patch("sys.argv", ["/usr/local/bin/inkdown", "--help"]):
            self.assertEqual(build_parser().prog, "inkdown")
        with patch("sys.argv", ["python -m inkdown"]):
            self.assertEqual(build_parser().prog, "inkdown")

    def test_screen_css_frames_paper_sheet_dimensions(self):
        css_a5 = build_css(PALETTES["nord"], "compact", "A5", True, False, "Title")
        css_land = build_css(PALETTES["nord"], "compact", "A4", True, False, "Title", landscape=True)
        self.assertIn("--screen-page-width: 148mm;", css_a5)
        self.assertIn("--screen-page-min-height: 210mm;", css_a5)
        self.assertIn("--screen-page-padding: 12mm 19mm 14mm 19mm;", css_a5)
        self.assertIn("@media screen {", css_a5)
        self.assertIn("column-fill: balance;", css_a5)
        self.assertIn("--screen-page-width: 297mm;", css_land)
        self.assertIn("--screen-page-min-height: 210mm;", css_land)

    def test_chapter_header_toggle_and_no_redundant_center_title(self):
        default_css = build_css(PALETTES["nord"], "compact", "A4", True, True, "Unique Doc Title")
        self.assertIn("@top-left { content: string(chapter);", default_css)
        self.assertNotIn("Unique Doc Title", default_css)

        hidden_css = build_css(
            PALETTES["nord"], "compact", "A4", True, False, "Title", chapter_header=False, duplex=True
        )
        self.assertIn("@top-left { content: none; }", hidden_css)
        self.assertNotIn("@top-right { content: string(chapter);", hidden_css)

    def test_header_right_modes_in_css_and_api(self):
        sec_css = build_css(PALETTES["nord"], "compact", "A4", True, False, "Title", header_right="section")
        self.assertIn("@top-right { content: string(section);", sec_css)

        duplex_read_css = build_css(
            PALETTES["nord"], "compact", "A4", True, False, "Title", header_right="read-on", duplex=True
        )
        self.assertIn('@top-left { content: "READ ON: ____ / ____ / ____";', duplex_read_css)
        self.assertIn('@top-right { content: "READ ON: ____ / ____ / ____";', duplex_read_css)

        rev_css = build_css(PALETTES["nord"], "compact", "A4", True, False, "Title", header_right="revision")
        self.assertIn('@top-right { content: "REV: [ ] 1  [ ] 2  [ ] 3";', rev_css)

        html_bytes, _ = render_api_payload(
            {
                "documents": [
                    {"name": "d.md", "content": "---\ndate: 2026-12-17\n---\n# Heading\n\nBody.\n", "base_url": "."}
                ],
                "format": "html",
                "options": {"header_right": "date"},
            }
        )
        self.assertIn('@top-right { content: "2026-12-17";', html_bytes.decode("utf-8"))

        with self.assertRaises(ValueError):
            render_api_payload(
                {"documents": [{"name": "a.md", "content": "# Hi"}], "options": {"header_right": "bogus"}}
            )

    def test_title_override_replaces_opening_h1_and_covers_missing_h1(self):
        replaced_bytes, _ = render_api_payload(
            {
                "documents": [{"name": "d.md", "content": "# Original Heading\n\n## Sub\n\nBody.\n", "base_url": "."}],
                "format": "html",
                "options": {"title": "Overridden Title", "toc": True},
            }
        )
        replaced_html = replaced_bytes.decode("utf-8")
        self.assertIn(">Overridden Title</h1>", replaced_html)
        self.assertNotIn(">Original Heading</h1>", replaced_html)
        self.assertIn("<span>Overridden Title</span>", replaced_html)

        added_bytes, _ = render_api_payload(
            {
                "documents": [{"name": "d.md", "content": "No H1 paragraph only.\n", "base_url": "."}],
                "format": "html",
                "options": {"title": "Injected Title"},
            }
        )
        self.assertIn(">Injected Title</h1>", added_bytes.decode("utf-8"))

        merged_bytes, _ = render_api_payload(
            {
                "documents": [
                    {"name": "a.md", "content": "# One\n\nA.\n", "base_url": ".", "included": True},
                    {"name": "b.md", "content": "# Two\n\nB.\n", "base_url": ".", "included": True},
                ],
                "merge": True,
                "format": "html",
                "options": {"title": "Packet Cover", "toc": False},
            }
        )
        self.assertIn('<div class="merged-cover"><h1>Packet Cover</h1></div>', merged_bytes.decode("utf-8"))

    def test_pdf_render_coordinator_coalesces_superseded_jobs(self):
        import threading
        from inkdown.cli import RenderCancelledError
        from inkdown.web import PdfRenderCoordinator

        coord = PdfRenderCoordinator()
        started_first = threading.Event()
        release_first = threading.Event()
        seen_calls: list[str] = []

        def fake_render(payload, *, cancel_check=None):
            text = payload["documents"][0]["content"]
            seen_calls.append(text)
            if text == "first":
                started_first.set()
                release_first.wait(timeout=2.0)
                if cancel_check and cancel_check():
                    raise RenderCancelledError("cancelled")
            return b"%PDF-ok", {"Content-Type": "application/pdf"}

        try:
            with patch("inkdown.web.render_api_payload", side_effect=fake_render):
                results: dict[str, object] = {}

                def run_job(label: str):
                    try:
                        results[label] = coord.render({"documents": [{"name": "a.md", "content": label}], "format": "pdf"})
                    except Exception as exc:
                        results[label] = exc

                t1 = threading.Thread(target=run_job, args=("first",))
                t1.start()
                self.assertTrue(started_first.wait(timeout=2.0))

                t2 = threading.Thread(target=run_job, args=("second",))
                t3 = threading.Thread(target=run_job, args=("third",))
                t2.start()
                # Wait briefly so t2 queues before t3 supersedes it cleanly
                threading.Event().wait(0.05)
                t3.start()
                release_first.set()

                t1.join(timeout=3.0)
                t2.join(timeout=3.0)
                t3.join(timeout=3.0)

            self.assertIsInstance(results["first"], RenderCancelledError)
            self.assertIsInstance(results["second"], RenderCancelledError)
            self.assertIsInstance(results["third"], tuple)
            self.assertEqual(seen_calls, ["first", "third"])
        finally:
            coord.close()

    def test_library_checksums_dynamic_init_and_delete(self):
        import json
        import threading
        import urllib.error
        import urllib.request

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_dir = root / "workspace"
            tmp_dir = root / "tmpbind"
            ws_dir.mkdir()
            tmp_dir.mkdir()

            with patch.dict(
                "os.environ",
                {
                    "INKDOWN_WORKSPACE": str(ws_dir),
                    "INKDOWN_TEMP_DIR": str(tmp_dir),
                    "INKDOWN_ALLOW_DISK": "1",
                },
            ):
                args = build_parser().parse_args(["--ui", "--no-open"])
                server = create_server("127.0.0.1", 0, args, set())
                port = server.server_address[1]
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    def get_json(path: str):
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
                            return r.status, json.loads(r.read().decode("utf-8"))

                    def post_json(path: str, payload: dict):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}{path}",
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))

                    # Empty workspace + empty temp starts with welcome sample
                    _, init0 = get_json("/api/init")
                    self.assertEqual([d["name"] for d in init0["documents"]], ["welcome.md"])

                    # Import two folders sharing duplicate content
                    post_json(
                        "/api/workspace/import",
                        {"batch_name": "pack-a", "files": [{"name": "a.md", "content": "# Shared\n"}]},
                    )
                    post_json(
                        "/api/workspace/import",
                        {"batch_name": "pack-b", "files": [{"name": "b.md", "content": "# Shared\n"}]},
                    )

                    # Dynamic /api/init picks up latest uploaded folder instead of welcome.md
                    _, init1 = get_json("/api/init")
                    self.assertEqual([d["name"] for d in init1["documents"]], ["b.md"])
                    self.assertEqual(init1["library"]["total_files"], 2)
                    self.assertEqual(init1["library"]["uploaded_files"], 2)

                    # Even when workspace has README.md, uploaded_files counts only uploaded folders first
                    (ws_dir / "README.md").write_text("# Repo Readme\n", encoding="utf-8")
                    _, lib = get_json("/api/workspace/library")
                    self.assertEqual(lib["uploaded_files"], 2)
                    self.assertEqual(lib["total_files"], 3)
                    self.assertEqual(lib["folders"][0]["kind"], "upload")
                    self.assertEqual(lib["folders"][-1]["kind"], "workspace")
                    upload_files = [f for folder in lib["folders"] if folder["kind"] == "upload" for f in folder["files"]]
                    self.assertTrue(all(f["duplicate"] for f in upload_files))

                    # Single file open from library
                    file_entry = upload_files[0]
                    _, loaded = post_json(
                        "/api/workspace/load-file",
                        {"source_path": file_entry["source_path"], "rel_path": file_entry["rel_path"]},
                    )
                    self.assertEqual(loaded["document"]["checksum"], file_entry["checksum"])

                    # Deleting workspace folder is rejected; deleting temp folder succeeds
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        post_json("/api/workspace/delete", {"path": str(ws_dir)})
                    self.assertEqual(ctx.exception.code, 403)
                    ctx.exception.close()

                    _, del_res = post_json("/api/workspace/delete", {"path": str(tmp_dir / "pack-a")})
                    self.assertEqual(del_res["library"]["uploaded_files"], 1)
                    self.assertEqual(del_res["library"]["total_files"], 2)
                finally:
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()
