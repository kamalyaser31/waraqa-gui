"""Self-update checker and safe Windows portable updater using stdlib only."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

APP_VERSION = "0.1.1"
GITHUB_REPO = "kamalyaser31/waraqa-gui"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_VERSION_PART_RE = re.compile(r"\d+")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_CHUNK_SIZE = 64 * 1024


class UpdateError(RuntimeError):
    """Raised when checking, verifying, or launching an update fails."""


@dataclass(frozen=True)
class ReleaseInfo:
    """Metadata for a downloadable Windows release published on GitHub."""

    tag: str
    version: str
    html_url: str
    asset_name: str
    download_url: str
    size_bytes: int
    sha256: str
    notes: str = ""


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a semantic version string such as 'v0.10.2' into integer parts."""
    cleaned = raw.strip().lstrip("vV")
    parts = [int(match) for match in _VERSION_PART_RE.findall(cleaned)]
    return tuple(parts) if parts else (0,)


def _normalize_version_tuple(parts: tuple[int, ...], width: int) -> tuple[int, ...]:
    return parts + (0,) * (width - len(parts))


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True when latest represents a strictly higher version than current."""
    latest_parts = parse_version(latest)
    current_parts = parse_version(current)
    width = max(len(latest_parts), len(current_parts))
    return _normalize_version_tuple(latest_parts, width) > _normalize_version_tuple(
        current_parts, width
    )


def _extract_sha256(raw_digest: object) -> str:
    if not isinstance(raw_digest, str):
        return ""
    match = _DIGEST_RE.match(raw_digest.strip())
    return match.group(1).lower() if match else ""


def _validate_download_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and host in ALLOWED_DOWNLOAD_HOSTS


def select_windows_asset(release_data: dict[str, object]) -> dict[str, object] | None:
    """Choose the Windows portable zip asset from a GitHub release payload."""
    assets = release_data.get("assets")
    if not isinstance(assets, list):
        return None
    zip_assets = [
        item
        for item in assets
        if isinstance(item, dict) and str(item.get("name", "")).lower().endswith(".zip")
    ]
    for item in zip_assets:
        if "windows" in str(item.get("name", "")).lower():
            return item
    return zip_assets[0] if zip_assets else None


def parse_release_payload(
    release_data: dict[str, object], current_version: str = APP_VERSION
) -> ReleaseInfo | None:
    """Convert GitHub latest-release JSON into ReleaseInfo if newer, else None."""
    if release_data.get("draft") or release_data.get("prerelease"):
        return None
    tag = str(release_data.get("tag_name", "")).strip()
    if not tag or not is_newer_version(tag, current_version):
        return None
    asset = select_windows_asset(release_data)
    if asset is None:
        return None
    download_url = str(asset.get("browser_download_url", "")).strip()
    if not _validate_download_url(download_url):
        raise UpdateError("رابط تحميل التحديث غير موثوق أو غير مدعوم.")
    raw_size = asset.get("size", 0)
    size_bytes = int(raw_size) if isinstance(raw_size, (int, float)) else 0
    return ReleaseInfo(
        tag=tag,
        version=tag.lstrip("vV"),
        html_url=str(release_data.get("html_url", "")).strip()
        or f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}",
        asset_name=str(asset.get("name", "")).strip(),
        download_url=download_url,
        size_bytes=max(0, size_bytes),
        sha256=_extract_sha256(asset.get("digest")),
        notes=str(release_data.get("body", "")).strip(),
    )


def check_latest_release(
    current_version: str = APP_VERSION, timeout: float = 10.0
) -> ReleaseInfo | None:
    """Query GitHub Releases API and return newer ReleaseInfo if available."""
    req = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"WaraqaGUI/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise UpdateError(f"تعذّر الاتصال بخادم التحديثات: {exc}") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpdateError("تعذّر قراءة بيانات الإصدار الأحدث من GitHub.") from exc
    if not isinstance(payload, dict):
        raise UpdateError("استجابة غير متوقعة من خادم التحديثات.")
    return parse_release_payload(payload, current_version=current_version)


def is_dir_writable(target_dir: Path) -> bool:
    """Check whether files can be created inside target_dir without elevation."""
    probe = target_dir / f".waraqa-write-test-{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def download_and_verify_release(
    info: ReleaseInfo,
    dest_dir: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Download release zip to dest_dir, verifying SHA-256 when provided."""
    if not _validate_download_url(info.download_url):
        raise UpdateError("رابط تحميل التحديث غير موثوق.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    part_path = dest_dir / f"{info.asset_name}.part"
    final_path = dest_dir / info.asset_name
    req = urllib.request.Request(
        info.download_url,
        headers={"User-Agent": f"WaraqaGUI/{APP_VERSION}"},
    )
    hasher = hashlib.sha256()
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            header_len = resp.headers.get("Content-Length")
            total = (
                int(header_len)
                if header_len and header_len.isdigit()
                else info.size_bytes
            )
            with part_path.open("wb") as handle:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateError("أُلغي تحميل التحديث.")
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
    except UpdateError:
        part_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        part_path.unlink(missing_ok=True)
        raise UpdateError(f"تعذّر تحميل ملف التحديث: {exc}") from exc

    digest = hasher.hexdigest().lower()
    if info.sha256 and digest != info.sha256:
        part_path.unlink(missing_ok=True)
        raise UpdateError("فشل التحقق من سلامة ملف التحديث (عدم تطابق SHA-256).")
    if final_path.exists():
        final_path.unlink(missing_ok=True)
    part_path.replace(final_path)
    return final_path


def _ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_apply_update_script(
    zip_path: Path, app_dir: Path, exe_path: Path, pid: int, staging_dir: Path
) -> str:
    """Build a PowerShell script that replaces app files after exit, keeping config."""
    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"$targetPid = {int(pid)}",
            f"$zipPath = {_ps_quote(zip_path)}",
            f"$appDir = {_ps_quote(app_dir)}",
            f"$exePath = {_ps_quote(exe_path)}",
            f"$staging = {_ps_quote(staging_dir)}",
            "for ($i = 0; $i -lt 60; $i++) {",
            "  if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {",
            "    break",
            "  }",
            "  Start-Sleep -Milliseconds 500",
            "}",
            "try {",
            "  if (Test-Path $staging) {",
            "    Remove-Item -LiteralPath $staging -Recurse -Force",
            "  }",
            "  New-Item -ItemType Directory -Force -Path $staging | Out-Null",
            "  Add-Type -AssemblyName System.IO.Compression.FileSystem",
            "  [System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath, $staging)",
            "  $nested = Join-Path $staging 'WaraqaGUI'",
            "  $sourceRoot = if (Test-Path (Join-Path $nested 'WaraqaGUI.exe')) {",
            "    $nested",
            "  } else {",
            "    $staging",
            "  }",
            "  Get-ChildItem -LiteralPath $sourceRoot -Recurse -File |"
            " ForEach-Object {",
            "    $rel = $_.FullName.Substring($sourceRoot.Length)",
            "    $rel = $rel.TrimStart('\\', '/')",
            "    if ($rel -ieq 'config.ini') { return }",
            "    $dest = Join-Path $appDir $rel",
            "    $destDir = Split-Path -Parent $dest",
            "    if (-not (Test-Path $destDir)) {",
            "      New-Item -ItemType Directory -Force -Path $destDir | Out-Null",
            "    }",
            "    Copy-Item -LiteralPath $_.FullName -Destination $dest -Force",
            "  }",
            "  Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue",
            "  Remove-Item -LiteralPath $staging -Recurse -Force "
            "-ErrorAction SilentlyContinue",
            "  Start-Process -FilePath $exePath -WorkingDirectory $appDir | Out-Null",
            "} catch {",
            "  $errLog = Join-Path $appDir 'update-error.log'",
            "  $_.Exception.Message | Out-File -LiteralPath $errLog -Encoding utf8",
            "  try {",
            "    Add-Type -AssemblyName System.Windows.Forms",
            "    [System.Windows.Forms.MessageBox]::Show(",
            "      ('تعذّر إكمال التحديث التلقائي: ' + $_.Exception.Message),",
            "      'تحديث ورقة'",
            "    ) | Out-Null",
            "  } catch {}",
            "  if (Test-Path $exePath) {",
            "    Start-Process -FilePath $exePath -WorkingDirectory $appDir | Out-Null",
            "  }",
            "} finally {",
            "  Remove-Item -LiteralPath $PSCommandPath -Force "
            "-ErrorAction SilentlyContinue",
            "}",
            "",
        ]
    )


def launch_update_script(
    zip_path: Path, app_dir: Path, exe_path: Path, pid: int | None = None
) -> Path:
    """Write and spawn the detached PowerShell update applier script on Windows."""
    if os.name != "nt":
        raise UpdateError("التثبيت التلقائي مدعوم على نظام Windows فقط.")
    temp_root = Path(tempfile.mkdtemp(prefix="waraqa-apply-"))
    staging_dir = temp_root / "extracted"
    script_path = temp_root / "apply_update.ps1"
    script_body = build_apply_update_script(
        zip_path=zip_path,
        app_dir=app_dir,
        exe_path=exe_path,
        pid=os.getpid() if pid is None else pid,
        staging_dir=staging_dir,
    )
    script_path.write_text(script_body, encoding="utf-8-sig")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "DETACHED_PROCESS", 0
    )
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            creationflags=creation_flags,
            close_fds=True,
        )
    except OSError as exc:
        raise UpdateError(f"تعذّر تشغيل سكربت تطبيق التحديث: {exc}") from exc
    return script_path
