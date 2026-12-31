"""Targeted manual test suite for waraqa_runner logic."""

from __future__ import annotations

import tempfile
from pathlib import Path

from updater import (
    build_apply_update_script,
    is_newer_version,
    parse_release_payload,
    parse_version,
)
from waraqa_runner import (
    DEFAULT_PAGE_SEPARATOR,
    AppSettings,
    BookJobRequest,
    JobMetrics,
    LineJobRequest,
    build_book_command,
    build_line_command,
    build_process_env,
    detect_offline_model_hint,
    diff_help_flags,
    extract_page_number,
    find_default_waraqa_exe,
    format_help_report,
    format_performance_report,
    load_settings,
    parse_help_flags,
    parse_output_paths,
    parse_progress_line,
    recommended_max_workers,
    save_last_dirs,
    save_settings,
    split_extra_args,
    split_stream_chunks,
)

ACTUAL_HELP_SAMPLE = """\
usage: waraqa [-h] [-o OUT] [--pages PAGES] [--page] [--title TITLE]
              [--version VERSION] [--model MODEL]
              [--layout-model LAYOUT_MODEL] [--model-dir MODEL_DIR]
              [--workers WORKERS] [--page-breaks]
              [--page-separator PAGE_SEPARATOR] [--no-crop] [--no-split]
              [--no-english] [-V]
              inputs [inputs ...]

Arabic OCR for modern and classical (turath) text lines, pages, and whole
books.

positional arguments:
  inputs                PDF files, page images, or line images

options:
  -h, --help            show this help message and exit
  -o, --out OUT         output folder for books (default: next to the first
                        input)
  --pages PAGES         PDF pages to convert, e.g. 1-20,25 (default: all)
  --page                treat images as whole pages, not single lines
  --title TITLE         book title in the EPUB/DOCX (default: file name)
  --version VERSION     reader model version (e.g. v1, v1-int8; default: v1)
  --model MODEL         path to a local reader .onnx model
  --layout-model LAYOUT_MODEL
                        path to a local turath layout .onnx model
  --model-dir MODEL_DIR
                        directory containing local models/ and book/ ONNX
                        files
  --workers WORKERS     books: parallel worker processes for multi-core CPU
                        conversion
  --page-breaks         books: keep strict physical page boundaries in EPUB,
                        DOCX, Markdown, and HTML
  --page-separator PAGE_SEPARATOR
                        books: per-page separator template for book.txt
                        (supports {page} and {printed_page}; empty disables)
  --no-crop             lines: do not auto-crop margins
  --no-split            lines: read as one line without splitting
  --no-english          books: disable secondary English reader
  -V                    show program's version number and exit

images of single text lines are read as lines; PDFs (or --page images) are
converted as books
"""


def _expect_raises(exc_type: type[Exception], fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except exc_type:
        return
    raise AssertionError(f"Expected {exc_type.__name__} from {fn.__name__}")


def test_book_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        model_file = root / "v1.onnx"
        layout_file = root / "layout.onnx"
        model_dir = root / "models_dir"
        model_file.write_bytes(b"")
        layout_file.write_bytes(b"")
        model_dir.mkdir()
        exe = root / "waraqa.exe"

        settings = AppSettings(
            version="v1",
            workers=4,
            page_breaks=True,
            no_english=True,
            page_separator="",
            model_path=str(model_file),
            layout_model_path=str(layout_file),
            model_dir=str(model_dir),
            extra_args='--custom "كتاب الفقه" --path="C:\\كتب عربية\\a.onnx"',
        )
        cmd = build_book_command(
            exe,
            BookJobRequest(
                inputs=[str(root / "book.pdf")],
                out_dir=str(root / "out"),
                pages="1-10, 15",
                title="شرح كتاب",
                settings=settings,
            ),
        )
        assert "--page-breaks" in cmd
        assert "--no-english" in cmd
        assert cmd[cmd.index("--page-separator") + 1] == ""
        assert cmd[cmd.index("--pages") + 1] == "1-10,15"
        assert "--model" in cmd and "--layout-model" in cmd and "--model-dir" in cmd
        assert "كتاب الفقه" in cmd
        assert "--path=C:\\كتب عربية\\a.onnx" in cmd
        assert "--page" not in cmd

        # Images with --page enabled vs disabled
        img_settings = AppSettings(page_images=True)
        img_cmd = build_book_command(
            exe,
            BookJobRequest(inputs=["p1.png", "p2.jpg"], settings=img_settings),
        )
        assert "--page" in img_cmd
        assert img_cmd[img_cmd.index("--page-separator") + 1] == DEFAULT_PAGE_SEPARATOR
        _expect_raises(
            ValueError,
            build_book_command,
            exe,
            BookJobRequest(inputs=["p1.png"], settings=AppSettings(page_images=False)),
        )
        # Mixed PDF+image, multiple PDFs, bad page ranges
        _expect_raises(
            ValueError,
            build_book_command,
            exe,
            BookJobRequest(inputs=["book.pdf", "p1.png"], settings=img_settings),
        )
        _expect_raises(
            ValueError,
            build_book_command,
            exe,
            BookJobRequest(inputs=["a.pdf", "b.pdf"], settings=AppSettings()),
        )
        for bad_range in ("0-5", "10-5", "abc"):
            _expect_raises(
                ValueError,
                build_book_command,
                exe,
                BookJobRequest(
                    inputs=["a.pdf"], pages=bad_range, settings=AppSettings()
                ),
            )


def test_line_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        model_file = root / "v1.onnx"
        model_dir = root / "models_dir"
        model_file.write_bytes(b"")
        model_dir.mkdir()
        exe = root / "waraqa.exe"

        settings = AppSettings(
            version="v1-int8",
            model_path=str(model_file),
            layout_model_path=str(root / "ignored_layout.onnx"),
            model_dir=str(model_dir),
            no_crop=True,
            no_split=True,
            extra_args="--extra-flag ok",
        )
        cmd = build_line_command(
            exe, LineJobRequest(inputs=["line1.png"], settings=settings)
        )
        assert "--no-crop" in cmd and "--no-split" in cmd
        assert "--model" in cmd and "--model-dir" in cmd
        assert "--layout-model" not in cmd
        assert cmd[-2:] == ["--extra-flag", "ok"]

        _expect_raises(
            ValueError,
            build_line_command,
            exe,
            LineJobRequest(inputs=["book.pdf"], settings=AppSettings()),
        )


def test_split_extra_args_and_env() -> None:
    tokens = split_extra_args('--title "كتاب الفقه" --model "D:\\كتب عربية\\v1.onnx"')
    assert tokens == ["--title", "كتاب الفقه", "--model", "D:\\كتب عربية\\v1.onnx"]
    assert split_extra_args('--title="شرح كتاب"') == ["--title=شرح كتاب"]
    assert split_extra_args('--page-separator ""') == ["--page-separator", ""]
    assert split_extra_args("   ") == []
    _expect_raises(ValueError, split_extra_args, '--title "غير مغلق')

    env_plain = build_process_env({"PATH": "x"})
    assert env_plain["PYTHONUTF8"] == "1"
    assert env_plain["PYTHONIOENCODING"] == "utf-8"
    assert "WARAQA_HUB_REPO" not in env_plain
    env_repo = build_process_env({"PATH": "x"}, hub_repo="org/custom")
    assert env_repo["WARAQA_HUB_REPO"] == "org/custom"


def test_help_compatibility() -> None:
    found = parse_help_flags(ACTUAL_HELP_SAMPLE)
    compat = diff_help_flags(found)
    assert compat.is_compatible, f"Unexpected diff: {compat}"
    assert "متوافق" in format_help_report(compat)

    modified = ACTUAL_HELP_SAMPLE.replace(
        "  --no-english          books: disable secondary English reader",
        "  --rtl-only            books: rtl mode",
    )
    diff = diff_help_flags(parse_help_flags(modified))
    assert diff.added == ("--rtl-only",)
    assert diff.removed == ("--no-english",)
    report = format_help_report(diff)
    assert "--rtl-only" in report and "--no-english" in report


def test_stream_outputs_and_offline_hint() -> None:
    lines, tail = split_stream_chunks("", "page 1: p1\rpage 12: book_p0012\rpartial")
    assert lines == ["page 1: p1", "page 12: book_p0012"]
    assert tail == "partial"
    assert parse_progress_line(lines[1]) == "جارٍ معالجة الصفحة 12: book_p0012"
    assert parse_progress_line("plain log message") is None

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        docx = out_dir / "book.docx"
        html = out_dir / "book.html"
        docx.write_bytes(b"")
        html.write_bytes(b"")
        found = parse_output_paths(
            f"{docx}\nbook.docx\n", effective_out_dir=out_dir, cwd=out_dir
        )
        assert [p.name for p in found] == ["book.docx", "book.html"]

    assert (
        detect_offline_model_hint("LocalEntryNotFoundError: missing v1-int8")
        is not None
    )
    assert detect_offline_model_hint("generic crash") is None


def test_settings_roundtrip_and_state_isolation() -> None:
    expected_workers = 2 if recommended_max_workers() >= 2 else 1
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "config.ini"
        settings = AppSettings(
            version="v1",
            workers=expected_workers,
            page_breaks=True,
            no_english=True,
            page_separator="",
            extra_args='--fmt "%s%%"',
            sound_muted=True,
            last_input_dir=str(Path(tmp) / "in"),
            last_output_dir=str(Path(tmp) / "out"),
        )
        save_settings(cfg, settings)
        # Re-save with UTF-8 BOM to verify BOM tolerance
        cfg.write_bytes(b"\xef\xbb\xbf" + cfg.read_bytes())

        loaded = load_settings(cfg)
        assert loaded.workers == expected_workers
        assert loaded.page_breaks is True
        assert loaded.no_english is True
        assert loaded.page_separator == ""
        assert loaded.extra_args == '--fmt "%s%%"'
        assert loaded.sound_muted is True
        assert loaded.last_input_dir == settings.last_input_dir

        # save_last_dirs must update [state] without overwriting [waraqa]
        save_last_dirs(cfg, "new_in", "new_out")
        reloaded = load_settings(cfg)
        assert reloaded.last_input_dir == "new_in"
        assert reloaded.last_output_dir == "new_out"
        assert reloaded.workers == expected_workers
        assert reloaded.sound_muted is True

        # Corrupt config falls back cleanly to defaults
        cfg.write_text("[broken", encoding="utf-8")
        assert load_settings(cfg) == AppSettings()


def test_performance_report() -> None:
    assert extract_page_number("page 12: book_p0012") == 12
    assert extract_page_number("plain log message") is None

    book_report = format_performance_report(
        JobMetrics(
            mode="book",
            outcome="اكتمل بنجاح",
            elapsed_seconds=10.0,
            version="v1",
            workers=4,
            pages_processed=5,
            files_count=7,
            total_output_bytes=2 * 1024 * 1024,
        )
    )
    assert "تحويل كتاب" in book_report
    assert "المتوسط لكل صفحة: 2.00 ثانية" in book_report
    assert "2.00 ميجابايت" in book_report

    line_report = format_performance_report(
        JobMetrics(
            mode="line",
            outcome="اكتمل بنجاح",
            elapsed_seconds=1.5,
            version="v1",
            items_count=3,
        )
    )
    assert "قراءة سطر" in line_report
    assert "المتوسط لكل صورة: 0.50 ثانية" in line_report


def test_find_bundled_waraqa_exe() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app_dir = Path(tmp)
        bundled = app_dir / "waraqa.exe"
        bundled.write_bytes(b"")
        assert find_default_waraqa_exe(base_dir=app_dir) == bundled.resolve()


def test_updater_logic() -> None:
    assert parse_version("v0.10.2") == (0, 10, 2)
    assert is_newer_version("v0.10.0", "0.2.0") is True
    assert is_newer_version("v0.1.0", "0.1.0") is False
    assert is_newer_version("v0.1.0", "0.2.0") is False

    payload = {
        "tag_name": "v0.2.0",
        "draft": False,
        "prerelease": False,
        "html_url": "https://github.com/kamalyaser31/waraqa-gui/releases/tag/v0.2.0",
        "body": "تحديث جديد",
        "assets": [
            {
                "name": "WaraqaGUI-v0.2.0-windows-x64.zip",
                "size": 1000,
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": (
                    "https://github.com/kamalyaser31/waraqa-gui/releases/download/"
                    "v0.2.0/WaraqaGUI-v0.2.0-windows-x64.zip"
                ),
            }
        ],
    }
    info = parse_release_payload(payload, current_version="0.1.0")
    assert info is not None
    assert info.version == "0.2.0"
    assert info.sha256 == "a" * 64
    assert parse_release_payload(payload, current_version="0.2.0") is None

    bad_payload = {
        **payload,
        "assets": [
            {
                **payload["assets"][0],
                "browser_download_url": "https://evil.example/file.zip",
            }
        ],
    }
    _expect_raises(RuntimeError, parse_release_payload, bad_payload, "0.1.0")

    script = build_apply_update_script(
        zip_path=Path("C:/tmp/update'1.zip"),
        app_dir=Path("C:/برامج عربية/WaraqaGUI"),
        exe_path=Path("C:/برامج عربية/WaraqaGUI/WaraqaGUI.exe"),
        pid=1234,
        staging_dir=Path("C:/tmp/stage"),
    )
    assert "config.ini" in script
    assert "update''1.zip" in script
    assert "$targetPid = 1234" in script


def main() -> int:
    tests = (
        test_find_bundled_waraqa_exe,
        test_book_command,
        test_line_command,
        test_split_extra_args_and_env,
        test_help_compatibility,
        test_stream_outputs_and_offline_hint,
        test_settings_roundtrip_and_state_isolation,
        test_performance_report,
        test_updater_logic,
    )
    for test_fn in tests:
        test_fn()
        print(f"PASS: {test_fn.__name__}")
    print(f"ALL {len(tests)} TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
