"""Shortlist persistence, validation, comparison snapshots, and age formatting."""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .ranking import provider_error, provider_fields, validate_safe_url

MAX_SHORTLIST_BYTES = 2 << 20
_MAX_FIELD_LEN = 4096
_SUPPORTED_SCHEMES = ("https", "magnet")
_IP_PORT_RE = re.compile(r"\[[0-9a-fA-F:%._-]+\]:\d{1,5}|\b(?:\d{1,3}\.){3}\d{1,3}:\d{1,5}\b")


def _sanitize_observation_row(row: dict) -> dict:
    observation = {key: row[key] for key in ("report", "trial", "error", "sources") if key in row}
    raw_trial = observation.get("trial")
    if isinstance(raw_trial, dict):
        trial = {key: value for key, value in raw_trial.items() if key != "Peer"}
        detail = trial.get("Detail")
        if isinstance(detail, str):
            trial["Detail"] = _IP_PORT_RE.sub("[redacted]", detail)
        observation["trial"] = trial
    return observation


def comparison_input(rows: list[dict], query: str) -> dict:
    if not 1 <= len(rows) <= 5 or any(provider_error(row) for row in rows):
        raise ValueError("Select one to five torrent results")
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "query": query,
        "candidates": [provider_fields(row) for row in rows],
        "observations": [_sanitize_observation_row(row) for row in rows],
    }


def write_shortlist(path, case: dict) -> None:
    """Replace a local shortlist atomically via write_atomic (with fsync)."""
    data = json.dumps(case, indent=2, ensure_ascii=False).encode("utf-8")
    paths.write_atomic(Path(path), data)


def read_shortlist(path) -> tuple[dict, list[dict]]:
    """Read and strictly validate a saved shortlist capped at 2 MiB."""
    source_path = Path(path)
    lstat_info = os.lstat(source_path)
    if stat.S_ISLNK(lstat_info.st_mode) or not stat.S_ISREG(lstat_info.st_mode):
        raise ValueError("Shortlist must be a regular file.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(source_path, flags)
    close_fd = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Shortlist must be a regular file.")
        if st.st_size > MAX_SHORTLIST_BYTES:
            raise ValueError("Shortlist exceeds 2 MiB limit.")
        with os.fdopen(fd, "rb") as source:
            close_fd = False
            raw = source.read(MAX_SHORTLIST_BYTES + 1)
    finally:
        if close_fd:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > MAX_SHORTLIST_BYTES:
        raise ValueError("Shortlist exceeds 2 MiB limit.")
    case = json.loads(raw.decode("utf-8"))
    if not isinstance(case, dict):
        raise ValueError("Expected a saved shortlist of two to five releases.")
    if "query" in case and not isinstance(case["query"], str):
        raise ValueError("Shortlist query must be a string.")
    candidates = case.get("candidates")
    if case.get("shortlist_version") != 1 or not isinstance(candidates, list) or not 2 <= len(candidates) <= 5:
        raise ValueError("Expected a saved shortlist of two to five releases.")

    if "observations" in case:
        observations = case["observations"]
        if (
            not isinstance(observations, list)
            or len(observations) != len(candidates)
            or not all(isinstance(item, dict) for item in observations)
        ):
            raise ValueError("Shortlist observations do not match its releases.")
    else:
        observations = [{} for _ in candidates]

    chosen = case.get("chosen")
    if chosen is not None and (not isinstance(chosen, dict) or not isinstance(chosen.get("fileName"), str)):
        raise ValueError("Shortlist contains an invalid chosen release.")

    rows = []
    for row, observation in zip(candidates, observations):
        if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("fileName", "fileUrl", "siteUrl")):
            raise ValueError("Shortlist contains an invalid release.")
        if len(row["fileName"]) > _MAX_FIELD_LEN or len(row["siteUrl"]) > _MAX_FIELD_LEN:
            raise ValueError("Shortlist release field exceeds length limit.")
        try:
            validate_safe_url(row["fileUrl"], _SUPPORTED_SCHEMES)
        except ValueError as exc:
            raise ValueError("Shortlist contains an unsupported link.") from exc
        rows.append(dict(provider_fields(row), previous_observation=observation))
    return case, rows


def observation_age(value) -> str:
    """Format an ISO timestamp relative to now, treating naive values as UTC."""
    try:
        if not isinstance(value, str):
            return "time unknown"
        observed = datetime.fromisoformat(value)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=timezone.utc)
        seconds = max(0.0, (datetime.now(timezone.utc) - observed).total_seconds())
        if seconds < 60:
            return "just now"
        if seconds < 3600:
            return f"{int(seconds // 60)} minutes ago"
        if seconds < 86400:
            return f"{seconds / 3600:.1f} hours ago"
        return f"{seconds / 86400:.1f} days ago"
    except (ValueError, TypeError):
        return "time unknown"
