"""Pure command-building, settings, and output-parsing logic for Waraqa GUI."""

from __future__ import annotations

import configparser
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PAGE_SEPARATOR = "--- ص {page} ---"
DEFAULT_VERSION = "v1"
DEFAULT_WORKERS = 4
AVAILABLE_VERSIONS = ("v1", "v1-int8")
PDF_SUFFIXES = frozenset({".pdf"})
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})
BOOK_EXTRA_ARTIFACTS = ("book.html",)
KNOWN_FLAGS = frozenset(
    {
        "-h",
        "--help",
        "-o",
        "--out",
        "--pages",
        "--page",
        "--title",
        "--version",
        "--model",
        "--layout-model",
        "--model-dir",
        "--workers",
        "--page-breaks",
        "--page-separator",
        "--no-crop",
        "--no-split",
        "--no-english",
        "-V",
    }
)
NETWORK_ERROR_MARKERS = (
    "LocalEntryNotFoundError",
    "ConnectionError",
    "NameResolutionError",
    "MaxRetryError",
    "ReadTimeout",
    "OfflineModeIsEnabled",
    "huggingface_hub",
)

_PROGRESS_RE = re.compile(r"page\s+(\d+)\s*:\s*(.+)", re.IGNORECASE)
_PAGE_RANGE_RE = re.compile(r"\d+(?:\s*-\s*\d+)?(?:\s*,\s*\d+(?:\s*-\s*\d+)?)*")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FLAG_LINE_RE = re.compile(r"^ {1,4}-")
_FLAG_TOKEN_RE = re.compile(
    r"(?:^|[\s,])(--[a-zA-Z0-9][a-zA-Z0-9-]*|-[a-zA-Z])(?=$|[\s,=])"
)
_BOOL_FIELDS = (
    "page_breaks",
    "no_english",
    "page_images",
    "no_crop",
    "no_split",
    "sound_muted",
    "auto_update",
)
_TEXT_FIELDS = (
    "waraqa_exe",
    "model_path",
    "layout_model_path",
    "model_dir",
    "hub_repo",
    "extra_args",
)


@dataclass
class AppSettings:
    """User preferences persisted in config.ini."""

    waraqa_exe: str = ""
    version: str = DEFAULT_VERSION
    workers: int = DEFAULT_WORKERS
    page_breaks: bool = True
    no_english: bool = True
    page_images: bool = False
    page_separator: str = DEFAULT_PAGE_SEPARATOR
    no_crop: bool = False
    no_split: bool = False
    model_path: str = ""
    layout_model_path: str = ""
    model_dir: str = ""
    hub_repo: str = ""
    extra_args: str = ""
    sound_muted: bool = False
    auto_update: bool = True
    last_input_dir: str = ""
    last_output_dir: str = ""


@dataclass(frozen=True)
class ModelOverrides:
    """Optional local ONNX model paths passed to Waraqa CLI."""

    model_path: str = ""
    layout_model_path: str = ""
    model_dir: str = ""


@dataclass(frozen=True)
class BookJobRequest:
    """Parameters for a single book or full-page OCR run."""

    inputs: Sequence[str]
    out_dir: str = ""
    pages: str = ""
    title: str = ""
    settings: AppSettings = field(default_factory=AppSettings)


@dataclass(frozen=True)
class LineJobRequest:
    """Parameters for reading one or more single-line images."""

    inputs: Sequence[str]
    settings: AppSettings = field(default_factory=AppSettings)


@dataclass(frozen=True)
class HelpCompatibility:
    """Difference between live CLI flags and GUI-known flags."""

    added: tuple[str, ...]
    removed: tuple[str, ...]

    @property
    def is_compatible(self) -> bool:
        return not self.added and not self.removed


@dataclass(frozen=True)
class JobMetrics:
    """Measured runtime statistics for a completed Waraqa CLI run."""

    mode: str
    outcome: str
    elapsed_seconds: float
    version: str
    workers: int = 1
    pages_processed: int = 0
    files_count: int = 0
    total_output_bytes: int = 0
    items_count: int = 0


def strip_control_chars(raw: str) -> str:
    """Remove non-printable control characters while keeping spacing."""
    return _CONTROL_CHARS_RE.sub("", raw)


def clean_text(raw: str) -> str:
    """Remove control characters and trim surrounding whitespace."""
    return strip_control_chars(raw).strip()


def recommended_max_workers() -> int:
    """Return an upper bound for parallel worker processes."""
    return max(1, os.cpu_count() or 8)


def find_default_waraqa_exe(base_dir: Path | None = None) -> Path | None:
    """Locate waraqa executable bundled beside the app, in parent venvs, or PATH."""
    origin = (base_dir or Path(__file__).resolve().parent).resolve()
    exe_names = ("waraqa.exe", "waraqa") if os.name == "nt" else ("waraqa",)

    for name in exe_names:
        bundled = origin / name
        if bundled.is_file():
            return bundled

    rel_roots = (Path("repos") / "waraqa", Path("waraqa"))

    for ancestor in (origin, *origin.parents):
        for rel_root in rel_roots:
            for bin_dir in ("Scripts", "bin"):
                for name in exe_names:
                    candidate = ancestor / rel_root / ".venv" / bin_dir / name
                    if candidate.is_file():
                        return candidate

    found = shutil.which("waraqa")
    return Path(found) if found else None


def resolve_waraqa_exe(
    configured_path: str = "", base_dir: Path | None = None
) -> Path | None:
    """Return configured executable if it exists, else auto-detect."""
    cleaned = clean_text(configured_path)
    if cleaned:
        candidate = Path(cleaned)
        return candidate if candidate.is_file() else None
    return find_default_waraqa_exe(base_dir=base_dir)


def resolve_effective_output_dir(
    inputs: Sequence[str], out_dir: str = ""
) -> Path | None:
    """Return explicit output directory or stem folder next to first input."""
    cleaned_out = clean_text(out_dir)
    if cleaned_out:
        return Path(cleaned_out)
    valid_inputs = [clean_text(entry) for entry in inputs if clean_text(entry)]
    return Path(valid_inputs[0]).with_suffix("") if valid_inputs else None


def validate_page_range(pages: str) -> str | None:
    """Return Arabic error message for invalid page-range syntax, else None."""
    # Cases: empty / single page / valid range / reversed / zero / non-numeric
    cleaned = clean_text(pages)
    if not cleaned:
        return None
    if not _PAGE_RANGE_RE.fullmatch(cleaned):
        return "صيغة نطاق الصفحات غير صالحة. استخدم مثالاً نحو: 1-20,25"
    for segment in cleaned.split(","):
        error = _validate_page_segment(segment)
        if error:
            return error
    return None


def _validate_page_segment(segment: str) -> str | None:
    if "-" not in segment:
        return "أرقام الصفحات تبدأ من 1." if int(segment.strip()) < 1 else None
    start_str, end_str = segment.split("-", maxsplit=1)
    start_num, end_num = int(start_str.strip()), int(end_str.strip())
    if start_num < 1 or end_num < start_num:
        return "يجب أن يبدأ نطاق الصفحات من 1 ولا يقل آخره عن أوله."
    return None


def validate_book_inputs(inputs: Sequence[str], page_images: bool) -> list[str]:
    """Validate book inputs against single-job and PDF/image rules."""
    # Cases: empty / unsupported ext / mixed PDF+image / >1 PDF / images without --page
    cleaned = [clean_text(entry) for entry in inputs if clean_text(entry)]
    if not cleaned:
        raise ValueError("يجب اختيار ملف PDF أو صور صفحات واحدة على الأقل.")

    allowed = PDF_SUFFIXES | IMAGE_SUFFIXES
    for entry in cleaned:
        if Path(entry).suffix.lower() not in allowed:
            raise ValueError(f"صيغة ملف غير مدعومة: {Path(entry).name}")

    pdf_count = sum(
        1 for entry in cleaned if Path(entry).suffix.lower() in PDF_SUFFIXES
    )
    image_count = len(cleaned) - pdf_count
    if pdf_count > 0 and image_count > 0:
        raise ValueError("لا يمكن خلط ملف PDF مع صور في تشغيل واحد.")
    if pdf_count > 1:
        raise ValueError("يدعم هذا التطبيق ملف PDF واحداً فقط في كل تشغيل.")
    if pdf_count == 0 and not page_images:
        raise ValueError(
            "عند اختيار صور صفحات بلا ملف PDF يجب تفعيل خيار "
            "«معاملة الصور كصفحات كاملة»."
        )
    return cleaned


def validate_line_inputs(inputs: Sequence[str]) -> list[str]:
    """Validate line OCR inputs so only supported images are passed."""
    cleaned = [clean_text(entry) for entry in inputs if clean_text(entry)]
    if not cleaned:
        raise ValueError("يجب اختيار صورة سطر واحدة على الأقل.")
    for entry in cleaned:
        if Path(entry).suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError(f"تبويب صور الأسطر يقبل الصور فقط: {Path(entry).name}")
    return cleaned


def validate_model_overrides(overrides: ModelOverrides) -> ModelOverrides:
    """Verify configured local model files and directory exist when non-empty."""
    model = clean_text(overrides.model_path)
    layout = clean_text(overrides.layout_model_path)
    model_dir = clean_text(overrides.model_dir)
    if model and not Path(model).is_file():
        raise ValueError(f"ملف نموذج القارئ غير موجود: {model}")
    if layout and not Path(layout).is_file():
        raise ValueError(f"ملف نموذج التخطيط غير موجود: {layout}")
    if model_dir and not Path(model_dir).is_dir():
        raise ValueError(f"مجلد النماذج غير موجود: {model_dir}")
    return ModelOverrides(
        model_path=model, layout_model_path=layout, model_dir=model_dir
    )


def split_extra_args(raw: str) -> list[str]:
    """Split user-supplied CLI flags safely while preserving Windows backslashes."""
    # Cases: empty / "" empty arg / quoted Arabic path / --flag="quoted" / unclosed
    cleaned = clean_text(raw)
    if not cleaned:
        return []
    tokens: list[str] = []
    current: list[str] = []
    quote_char = ""
    in_token = False
    for ch in cleaned:
        if quote_char:
            if ch == quote_char:
                quote_char = ""
            else:
                current.append(ch)
        elif ch in ("'", '"'):
            quote_char = ch
            in_token = True
        elif ch.isspace():
            if in_token:
                tokens.append("".join(current))
                current = []
                in_token = False
        else:
            current.append(ch)
            in_token = True
    if quote_char:
        raise ValueError("توجد علامة تنصيص غير مغلقة في الوسيطات الإضافية.")
    if in_token:
        tokens.append("".join(current))
    return tokens


def _append_model_args(cmd: list[str], overrides: ModelOverrides) -> None:
    if overrides.model_path:
        cmd.extend(["--model", overrides.model_path])
    if overrides.layout_model_path:
        cmd.extend(["--layout-model", overrides.layout_model_path])
    if overrides.model_dir:
        cmd.extend(["--model-dir", overrides.model_dir])


def build_book_command(exe_path: Path, request: BookJobRequest) -> list[str]:
    """Build CLI argument vector for whole-book or full-page conversion."""
    settings = request.settings
    inputs = validate_book_inputs(request.inputs, settings.page_images)
    range_error = validate_page_range(request.pages)
    if range_error:
        raise ValueError(range_error)

    overrides = validate_model_overrides(
        ModelOverrides(
            model_path=settings.model_path,
            layout_model_path=settings.layout_model_path,
            model_dir=settings.model_dir,
        )
    )
    cmd = [str(exe_path), *inputs]
    out_dir = clean_text(request.out_dir)
    if out_dir:
        cmd.extend(["-o", out_dir])
    pages = clean_text(request.pages)
    if pages:
        cmd.extend(["--pages", re.sub(r"\s+", "", pages)])
    title = clean_text(request.title)
    if title:
        cmd.extend(["--title", title])
    cmd.extend(["--version", clean_text(settings.version) or DEFAULT_VERSION])
    cmd.extend(["--workers", str(max(1, int(settings.workers)))])
    _append_model_args(cmd, overrides)
    if settings.page_breaks:
        cmd.append("--page-breaks")
    # Pass --page-separator even when empty because omitting it restores the default.
    cmd.extend(["--page-separator", strip_control_chars(settings.page_separator)])
    if settings.no_english:
        cmd.append("--no-english")
    if settings.page_images and all(
        Path(p).suffix.lower() not in PDF_SUFFIXES for p in inputs
    ):
        cmd.append("--page")
    cmd.extend(split_extra_args(settings.extra_args))
    return cmd


def build_line_command(exe_path: Path, request: LineJobRequest) -> list[str]:
    """Build CLI argument vector for single-line image OCR."""
    settings = request.settings
    inputs = validate_line_inputs(request.inputs)
    overrides = validate_model_overrides(
        ModelOverrides(model_path=settings.model_path, model_dir=settings.model_dir)
    )
    cmd = [str(exe_path), *inputs]
    cmd.extend(["--version", clean_text(settings.version) or DEFAULT_VERSION])
    _append_model_args(cmd, overrides)
    if settings.no_crop:
        cmd.append("--no-crop")
    if settings.no_split:
        cmd.append("--no-split")
    cmd.extend(split_extra_args(settings.extra_args))
    return cmd


def build_process_env(
    base_env: Mapping[str, str] | None = None, hub_repo: str = ""
) -> dict[str, str]:
    """Return subprocess environment enforcing UTF-8 and optional hub repo override."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cleaned_repo = clean_text(hub_repo)
    if cleaned_repo:
        env["WARAQA_HUB_REPO"] = cleaned_repo
    return env


def split_stream_chunks(buffer: str, chunk: str) -> tuple[list[str], str]:
    """Split streaming stdout/stderr text on CR or LF, returning lines and tail."""
    normalized = (buffer + chunk).replace("\r\n", "\n").replace("\r", "\n")
    parts = normalized.split("\n")
    tail = parts.pop()
    return [part for part in parts if part.strip()], tail


def extract_page_number(line: str) -> int | None:
    """Return the 1-based page number from a Waraqa progress line, if present."""
    match = _PROGRESS_RE.search(clean_text(line))
    return int(match.group(1)) if match else None


def parse_progress_line(line: str) -> str | None:
    """Convert Waraqa stderr progress output into an Arabic status message."""
    match = _PROGRESS_RE.search(clean_text(line))
    if not match:
        return None
    return f"جارٍ معالجة الصفحة {match.group(1)}: {match.group(2).strip()}"


def _format_bytes(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} ميجابايت"
    return f"{size_bytes / 1024:.1f} كيلوبايت"


def format_performance_report(metrics: JobMetrics) -> str:
    """Build a concise Arabic performance report from measured job metrics."""
    mode_label = "تحويل كتاب" if metrics.mode == "book" else "قراءة سطر"
    lines = [
        f"نوع العملية: {mode_label}",
        f"النتيجة: {metrics.outcome}",
        f"الزمن الكلي: {metrics.elapsed_seconds:.2f} ثانية",
        f"إصدار النموذج: {metrics.version}",
    ]
    if metrics.mode == "book":
        lines.append(f"عدد العمليات (workers): {metrics.workers}")
        if metrics.pages_processed > 0:
            lines.append(f"عدد الصفحات المعالجة: {metrics.pages_processed}")
            avg_sec = metrics.elapsed_seconds / metrics.pages_processed
            lines.append(f"المتوسط لكل صفحة: {avg_sec:.2f} ثانية")
        if metrics.files_count > 0:
            size_text = _format_bytes(metrics.total_output_bytes)
            lines.append(f"الملفات الناتجة: {metrics.files_count} ({size_text})")
    elif metrics.items_count > 0:
        lines.append(f"عدد الصور: {metrics.items_count}")
        avg_sec = metrics.elapsed_seconds / metrics.items_count
        lines.append(f"المتوسط لكل صورة: {avg_sec:.2f} ثانية")
    return "\n".join(lines)


def detect_offline_model_hint(stderr_text: str) -> str | None:
    """Return an Arabic hint when stderr indicates a missing uncached model offline."""
    if any(marker in stderr_text for marker in NETWORK_ERROR_MARKERS):
        return (
            "تعذّر تحميل النموذج المطلوب. تحقّق من توفر ملفاته محلياً "
            "(مثلاً قد يكون v1 منزَّلاً دون v1-int8) أو من الاتصال بالشبكة."
        )
    return None


def parse_output_paths(
    stdout_text: str,
    effective_out_dir: Path | None = None,
    cwd: Path | None = None,
) -> list[Path]:
    """Extract existing output artifact paths from stdout and append book.html."""
    found_paths: list[Path] = []
    seen_keys: set[str] = set()

    def record(candidate: Path) -> None:
        if not candidate.exists():
            return
        key = str(candidate.resolve()).casefold()
        if key not in seen_keys:
            seen_keys.add(key)
            found_paths.append(candidate)

    for raw_line in stdout_text.splitlines():
        cleaned = clean_text(raw_line)
        if not cleaned:
            continue
        candidate = Path(cleaned)
        if not candidate.is_absolute() and cwd is not None:
            candidate = cwd / candidate
        record(candidate)

    if effective_out_dir and effective_out_dir.is_dir():
        for name in BOOK_EXTRA_ARTIFACTS:
            extra = effective_out_dir / name
            if extra.is_file():
                record(extra)

    return found_paths


def parse_help_flags(help_text: str) -> set[str]:
    """Extract CLI flag names from argparse --help option sections."""
    # Ignore usage, positional arguments, and epilog text to avoid false flags.
    flags: set[str] = set()
    in_options = False
    for raw_line in help_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if not raw_line.startswith(" ") and stripped.endswith(":"):
            in_options = stripped.lower() != "positional arguments:"
            continue
        if in_options and not raw_line.startswith(" "):
            in_options = False
            continue
        if not in_options or not _FLAG_LINE_RE.match(raw_line):
            continue
        option_col = re.split(r"\s{2,}", stripped, maxsplit=1)[0]
        flags.update(_FLAG_TOKEN_RE.findall(option_col))
    return flags


def diff_help_flags(
    found_flags: set[str], known_flags: frozenset[str] = KNOWN_FLAGS
) -> HelpCompatibility:
    """Compare discovered CLI flags against the flags modeled by this GUI."""
    return HelpCompatibility(
        added=tuple(sorted(found_flags - known_flags)),
        removed=tuple(sorted(known_flags - found_flags)),
    )


def format_help_report(compat: HelpCompatibility) -> str:
    """Format a screen-reader-friendly Arabic compatibility summary."""
    if compat.is_compatible:
        return "متوافق تماماً: جميع خيارات waraqa مطابقة لما تدعمه الواجهة."
    lines: list[str] = []
    if compat.added:
        lines.append(
            "خيارات جديدة في waraqa (يمكن تمريرها مؤقتاً في الوسيطات الإضافية): "
            + "، ".join(compat.added)
        )
    if compat.removed:
        lines.append("خيارات لم تعد ظاهرة في waraqa: " + "، ".join(compat.removed))
    return "\n".join(lines)


def _create_parser() -> configparser.ConfigParser:
    # interpolation=None prevents crashes on '%' in paths, separators, or extra_args.
    return configparser.ConfigParser(interpolation=None)


def load_settings(path: Path) -> AppSettings:
    """Load settings from config.ini, falling back cleanly if missing or corrupt."""
    settings = AppSettings()
    if not path.is_file():
        return settings
    parser = _create_parser()
    try:
        parser.read(path, encoding="utf-8-sig")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return settings
    if parser.has_section("waraqa"):
        _read_waraqa_section(parser["waraqa"], settings)
    if parser.has_section("state"):
        state = parser["state"]
        settings.last_input_dir = clean_text(
            state.get("last_input_dir", settings.last_input_dir)
        )
        settings.last_output_dir = clean_text(
            state.get("last_output_dir", settings.last_output_dir)
        )
    return settings


def _read_waraqa_section(
    section: configparser.SectionProxy, settings: AppSettings
) -> None:
    for field_name in _TEXT_FIELDS:
        setattr(settings, field_name, clean_text(section.get(field_name, "")))
    version = clean_text(section.get("version", DEFAULT_VERSION))
    settings.version = version if version in AVAILABLE_VERSIONS else DEFAULT_VERSION
    try:
        workers = section.getint("workers", DEFAULT_WORKERS)
    except ValueError:
        workers = DEFAULT_WORKERS
    settings.workers = max(1, min(workers, recommended_max_workers()))
    for field_name in _BOOL_FIELDS:
        try:
            setattr(
                settings,
                field_name,
                section.getboolean(field_name, getattr(settings, field_name)),
            )
        except ValueError:
            continue
    settings.page_separator = strip_control_chars(
        section.get("page_separator", DEFAULT_PAGE_SEPARATOR)
    )
    settings.last_input_dir = clean_text(section.get("last_input_dir", ""))
    settings.last_output_dir = clean_text(section.get("last_output_dir", ""))


def _write_parser(path: Path, parser: configparser.ConfigParser) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        parser.write(handle)


def save_settings(path: Path, settings: AppSettings) -> None:
    """Persist all [waraqa] options and preserve [state] folder history."""
    parser = _create_parser()
    if path.is_file():
        try:
            parser.read(path, encoding="utf-8-sig")
        except (configparser.Error, OSError, UnicodeDecodeError):
            parser = _create_parser()
    parser["waraqa"] = {
        **{name: clean_text(getattr(settings, name)) for name in _TEXT_FIELDS},
        "version": settings.version,
        "workers": str(max(1, int(settings.workers))),
        "page_separator": strip_control_chars(settings.page_separator),
        **{name: str(bool(getattr(settings, name))).lower() for name in _BOOL_FIELDS},
    }
    parser["state"] = {
        "last_input_dir": clean_text(settings.last_input_dir),
        "last_output_dir": clean_text(settings.last_output_dir),
    }
    _write_parser(path, parser)


def save_last_dirs(path: Path, last_input_dir: str, last_output_dir: str) -> None:
    """Update only [state] folder history so unsaved settings stay untouched."""
    parser = _create_parser()
    if path.is_file():
        try:
            parser.read(path, encoding="utf-8-sig")
        except (configparser.Error, OSError, UnicodeDecodeError):
            parser = _create_parser()
    parser["state"] = {
        "last_input_dir": clean_text(last_input_dir),
        "last_output_dir": clean_text(last_output_dir),
    }
    _write_parser(path, parser)
