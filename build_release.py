"""Build, smoke-test, package, and optionally publish WaraqaGUI Windows releases."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from updater import APP_VERSION
from waraqa_runner import build_process_env, diff_help_flags, parse_help_flags

BASE_DIR = Path(__file__).resolve().parent
VENV_DIR = BASE_DIR / ".venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
VENV_PYINSTALLER = VENV_DIR / "Scripts" / "pyinstaller.exe"
REQ_BUILD = BASE_DIR / "requirements-build.txt"
SPEC_FILE = BASE_DIR / "waraqa_gui.spec"
DIST_DIR = BASE_DIR / "dist"
BUNDLE_DIR = DIST_DIR / "WaraqaGUI"
CHANGELOG = BASE_DIR / "CHANGELOG.md"
PYPI_URL = "https://pypi.org/pypi/waraqa/json"
PIN_RE = re.compile(r"(?m)^(waraqa==)([^\s#]+)")
VERSION_RE = re.compile(r"(?m)^## \[([0-9]+\.[0-9]+\.[0-9]+[^\]]*)\]")


def _run(cmd: list[str], desc: str, env: dict[str, str] | None = None) -> None:
    print(f"==> {desc}...")
    result = subprocess.run(cmd, cwd=str(BASE_DIR), env=env)
    if result.returncode != 0:
        print(f"ERROR: {desc} failed (exit {result.returncode})", file=sys.stderr)
        sys.exit(result.returncode)


def _read_changelog_version() -> str:
    if not CHANGELOG.is_file():
        return "0.1.0"
    match = VERSION_RE.search(CHANGELOG.read_text(encoding="utf-8"))
    return match.group(1) if match else "0.1.0"


def _read_pinned_waraqa() -> str:
    match = PIN_RE.search(REQ_BUILD.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"Could not find 'waraqa==<version>' in {REQ_BUILD.name}")
    return match.group(2)


def _fetch_latest_pypi_waraqa() -> str | None:
    try:
        with urllib.request.urlopen(PYPI_URL, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data["info"]["version"])
    except (urllib.error.URLError, KeyError, ValueError, OSError) as exc:
        print(f"WARN: Could not query PyPI for waraqa version: {exc}", file=sys.stderr)
        return None


def _update_pinned_waraqa(new_version: str) -> None:
    text = REQ_BUILD.read_text(encoding="utf-8")
    updated, count = PIN_RE.subn(rf"\g<1>{new_version}", text, count=1)
    if count != 1:
        raise ValueError(f"Failed to update waraqa pin in {REQ_BUILD.name}")
    REQ_BUILD.write_text(updated, encoding="utf-8")
    print(f"Updated {REQ_BUILD.name}: waraqa=={new_version}")


def _check_engine_version(upgrade: bool) -> str:
    pinned = _read_pinned_waraqa()
    latest = _fetch_latest_pypi_waraqa()
    print(f"Engine version: pinned={pinned}, PyPI latest={latest or 'unknown'}")
    if latest and latest != pinned:
        if upgrade:
            _update_pinned_waraqa(latest)
            return latest
        print(
            f"NOTE: Newer waraqa {latest} is available. "
            "Re-run with --upgrade-engine to bump requirements-build.txt.",
            file=sys.stderr,
        )
    return pinned


def _ensure_venv_and_deps(install_deps: bool) -> None:
    if not VENV_PYTHON.is_file():
        _run([sys.executable, "-m", "venv", str(VENV_DIR)], "Creating .venv")
        install_deps = True
    if install_deps:
        _run(
            [str(VENV_PYTHON), "-m", "pip", "install", "-q", "--upgrade", "pip"],
            "Upgrading pip in .venv",
        )
        _run(
            [
                str(VENV_PYTHON),
                "-m",
                "pip",
                "install",
                "-q",
                "-r",
                str(REQ_BUILD),
            ],
            "Installing build requirements in .venv",
        )


def _build_bundle() -> None:
    _run(
        [
            str(VENV_PYINSTALLER),
            "--clean",
            "--noconfirm",
            "--log-level",
            "WARN",
            str(SPEC_FILE),
        ],
        "Building PyInstaller --onedir bundle",
    )


def _copy_release_docs() -> None:
    for name in ("LICENSE", "README.md", "CHANGELOG.md"):
        src = BASE_DIR / name
        if src.is_file():
            shutil.copy2(src, BUNDLE_DIR / name)
    lic_dir = BASE_DIR / "licenses"
    if lic_dir.is_dir():
        dest_dir = BUNDLE_DIR / "licenses"
        dest_dir.mkdir(parents=True, exist_ok=True)
        for item in lic_dir.iterdir():
            if item.is_file():
                shutil.copy2(item, dest_dir / item.name)
    cfg = BUNDLE_DIR / "config.ini"
    if cfg.exists():
        cfg.unlink()


def _smoke_test_bundle() -> str:
    gui_exe = BUNDLE_DIR / "WaraqaGUI.exe"
    cli_exe = BUNDLE_DIR / "waraqa.exe"
    for path in (gui_exe, cli_exe):
        if not path.is_file():
            raise FileNotFoundError(f"Missing expected executable: {path}")

    env = build_process_env()
    ver_res = subprocess.run(
        [str(cli_exe), "-V"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )
    if ver_res.returncode != 0:
        raise RuntimeError(
            f"waraqa.exe -V failed ({ver_res.returncode}): {ver_res.stderr}"
        )
    engine_ver = ver_res.stdout.strip() or ver_res.stderr.strip()
    print(f"Smoke test OK: {engine_ver}")

    help_res = subprocess.run(
        [str(cli_exe), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
        check=False,
    )
    if help_res.returncode != 0:
        raise RuntimeError(
            f"waraqa.exe --help failed ({help_res.returncode}): {help_res.stderr}"
        )
    compat = diff_help_flags(parse_help_flags(help_res.stdout))
    if not compat.is_compatible:
        print(
            f"WARN: CLI flag drift detected! added={compat.added}, "
            f"removed={compat.removed}",
            file=sys.stderr,
        )
    return engine_ver


def _create_zip(version: str) -> tuple[Path, str]:
    zip_path = DIST_DIR / f"WaraqaGUI-v{version}-windows-x64.zip"
    if zip_path.exists():
        zip_path.unlink()
    print(f"==> Packaging {zip_path.name}...")
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for file_path in sorted(BUNDLE_DIR.rglob("*")):
            if file_path.is_file() and file_path.name != "config.ini":
                arcname = Path("WaraqaGUI") / file_path.relative_to(BUNDLE_DIR)
                archive.write(file_path, arcname=arcname.as_posix())

    digest = hashlib.sha256()
    with zip_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    sha256 = digest.hexdigest()
    print(f"Archive ready: {zip_path} ({size_mb:.1f} MB)")
    print(f"SHA-256: {sha256}")
    return zip_path, sha256


def _publish_release(
    version: str, zip_path: Path, engine_ver: str, sha256: str
) -> None:
    tag = f"v{version}"
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    notes = (
        f"نسخة Windows محمولة (`--onedir`) تضم واجهة `WaraqaGUI.exe` "
        f"العربية المتوافقة مع NVDA ومحرك `{engine_ver}` المدمج (`Apache-2.0`).\n\n"
        f"- **SHA-256:** `{sha256}`\n"
        f"- **الحجم:** {size_mb:.1f} MB\n"
        "- **طريقة الاستخدام:** فك الضغط في أي مجلد قابل للكتابة ثم شغّل "
        "`WaraqaGUI.exe` مباشرة دون حاجة لتثبيت Python أو `waraqa`.\n"
        "- **النماذج:** تُنزَّل تلقائياً عند أول تحويل ثم يعمل التطبيق دون إنترنت.\n"
        "- **التحديث:** فك ضغط الإصدار الأحدث فوق المجلد نفسه؛ لا يحوي الأرشيف "
        "`config.ini` فتبقى إعداداتك محفوظة.\n"
        "- **الرخص:** الواجهة تحت MIT والمحرك تحت `Apache-2.0` "
        "(مرفقان داخل `licenses/`).\n"
    )
    notes_file = DIST_DIR / f"release-notes-{tag}.md"
    notes_file.write_text(notes, encoding="utf-8")
    try:
        _run(
            [
                "gh",
                "release",
                "create",
                tag,
                str(zip_path),
                "--title",
                f"Waraqa GUI {tag}",
                "--notes-file",
                str(notes_file),
            ],
            f"Publishing GitHub release {tag}",
        )
    finally:
        if notes_file.exists():
            notes_file.unlink()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build, smoke-test, and package WaraqaGUI for Windows releases."
    )
    parser.add_argument(
        "--version",
        default=None,
        help="Release version without leading 'v' (default: CHANGELOG entry).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only compare pinned waraqa version against PyPI and exit.",
    )
    parser.add_argument(
        "--upgrade-engine",
        action="store_true",
        help="Update waraqa pin in requirements-build.txt to latest PyPI version.",
    )
    parser.add_argument(
        "--reinstall",
        action="store_true",
        help="Force pip install -r requirements-build.txt even if .venv exists.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish the created zip archive with 'gh release create'.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    version = (args.version or _read_changelog_version()).lstrip("v")
    if version != APP_VERSION and not args.check_only:
        print(
            f"ERROR: Release version ({version}) does not match "
            f"updater.APP_VERSION ({APP_VERSION}). Update updater.py first.",
            file=sys.stderr,
        )
        return 1
    pinned = _check_engine_version(upgrade=args.upgrade_engine)
    if args.check_only:
        return 0

    _run([sys.executable, str(BASE_DIR / "run_tests.py")], "Running unit tests")
    _ensure_venv_and_deps(install_deps=args.reinstall or args.upgrade_engine)
    _build_bundle()
    _copy_release_docs()
    engine_ver = _smoke_test_bundle()
    zip_path, sha256 = _create_zip(version)

    print(f"\nDone: WaraqaGUI v{version} (engine pin {pinned}, {engine_ver})")
    if args.publish:
        _publish_release(version, zip_path, engine_ver, sha256)
    else:
        print(
            f"Publish command:\n"
            f'  gh release create v{version} "{zip_path}" '
            f'--title "Waraqa GUI v{version}"'
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
