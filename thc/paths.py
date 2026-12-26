"""Filesystem paths, cache eviction, and atomic file writes."""
from __future__ import annotations

import os
import re
import stat
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / ("healthchecker.exe" if os.name == "nt" else "healthchecker")
_HEX40_TORRENT_RE = re.compile(r"^[0-9a-f]{40}\.torrent$")
_STALE_TMP_SECONDS = 300


def cache_dir() -> Path:
    """Return the platform cache directory, honoring absolute THC_CACHE_DIR when non-empty."""
    custom = os.environ.get("THC_CACHE_DIR", "")
    if custom:
        candidate = Path(custom)
        if candidate.is_absolute():
            return candidate
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "torrent-healthchecker"
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "")
    base = Path(xdg_cache) if xdg_cache else Path.home() / ".cache"
    return base / "torrent-healthchecker"


def metadata_cache_dir() -> Path:
    """Return the metadata cache directory under cache_dir()."""
    return cache_dir() / "metadata"


METADATA_CACHE = metadata_cache_dir()


def evict_metadata_cache(
    directory: Path,
    max_age_days: float = 30,
    max_files: int = 200,
    max_total_bytes: int = 64 << 20,
) -> None:
    """Mirror Go cacheutil.EvictOld: ignore missing dir, skip symlinks/non-regular,
    remove expired files, then oldest mtime first until within limits."""
    target = Path(directory)
    try:
        with os.scandir(target) as scanned:
            entries = list(scanned)
    except FileNotFoundError:
        return

    now = time.time()
    max_age_seconds = max_age_days * 86400
    kept: list[tuple[float, str, int]] = []
    total_bytes = 0

    for entry in entries:
        full_path = entry.path
        name = entry.name
        is_torrent = bool(_HEX40_TORRENT_RE.fullmatch(name))
        is_tmp = name.startswith(".tmp-")
        if not is_torrent and not is_tmp:
            continue
        try:
            info = os.lstat(full_path)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        if is_tmp:
            if (now - info.st_mtime) > _STALE_TMP_SECONDS:
                try:
                    os.unlink(full_path)
                except OSError:
                    pass
            continue
        if max_age_days > 0 and (now - info.st_mtime) > max_age_seconds:
            try:
                os.unlink(full_path)
            except OSError:
                pass
            continue
        kept.append((info.st_mtime, full_path, info.st_size))
        total_bytes += info.st_size

    kept.sort(key=lambda item: (item[0], item[1]))
    count = len(kept)
    for _, full_path, size in kept:
        if count <= max_files and total_bytes <= max_total_bytes:
            break
        try:
            os.unlink(full_path)
        except OSError:
            pass
        count -= 1
        total_bytes -= size


def write_atomic(path: Path, data: bytes) -> None:
    """Write bytes atomically via temp file in same directory, flush + fsync, replace."""
    destination = Path(path)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            delete=False,
            prefix=".tmp-",
            suffix=".tmp",
        ) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
