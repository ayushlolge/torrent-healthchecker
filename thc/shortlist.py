"""Shortlist persistence, validation, comparison snapshots, and age formatting."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .ranking import normalize_url_scheme, provider_error, provider_fields

MAX_SHORTLIST_BYTES = 2 << 20
_SUPPORTED_SCHEMES = frozenset({"magnet", "https", "http"})


def comparison_input(rows: list[dict], query: str) -> dict:
    if not 1 <= len(rows) <= 5 or any(provider_error(row) for row in rows):
        raise ValueError("Select one to five torrent results")
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "query": query,
        "candidates": [provider_fields(row) for row in rows],
        "observations": [
            {key: row[key] for key in ("report", "trial", "error", "sources") if key in row}
            for row in rows
        ],
    }


def write_shortlist(path, case: dict) -> None:
    """Replace a local shortlist atomically via write_atomic (with fsync)."""
    data = json.dumps(case, indent=2, ensure_ascii=False).encode("utf-8")
    paths.write_atomic(Path(path), data)


def read_shortlist(path) -> tuple[dict, list[dict]]:
    """Read and strictly validate a saved shortlist capped at 2 MiB."""
    source_path = Path(path)
    if source_path.stat().st_size > MAX_SHORTLIST_BYTES:
        raise ValueError("Shortlist exceeds 2 MiB limit.")
    with source_path.open("rb") as source:
        raw = source.read(MAX_SHORTLIST_BYTES + 1)
    if len(raw) > MAX_SHORTLIST_BYTES:
        raise ValueError("Shortlist exceeds 2 MiB limit.")
    case = json.loads(raw.decode("utf-8"))
    if not isinstance(case, dict):
        raise ValueError("Expected a saved shortlist of two to five releases.")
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
        if normalize_url_scheme(row["fileUrl"]) not in _SUPPORTED_SCHEMES:
            raise ValueError("Shortlist contains an unsupported link.")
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
