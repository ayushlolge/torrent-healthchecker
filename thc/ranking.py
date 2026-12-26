"""Pure ranking, formatting, metadata merge, and add helpers (zero GUI imports)."""
from __future__ import annotations

import base64
import json
import math
import subprocess
from fractions import Fraction
from urllib.parse import urlsplit

from . import paths


def normalize_url_scheme(url: str) -> str:
    """Return the lowercase URL scheme, or empty string for invalid inputs."""
    if not isinstance(url, str):
        return ""
    return urlsplit(url).scheme.lower()


def validate_safe_url(url: str, allowed_schemes: tuple[str, ...]) -> str:
    """Validate scheme and reject control chars, spaces/tabs, and non-magnet fragments."""
    if not isinstance(url, str) or not url:
        raise ValueError("URL must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in (" ", "\t") for ch in url):
        raise ValueError("URL contains disallowed control or whitespace characters")
    scheme = normalize_url_scheme(url)
    if scheme not in allowed_schemes:
        raise ValueError(f"Unsupported URL scheme: {scheme!r}")
    if scheme != "magnet" and ("#" in url or urlsplit(url).fragment):
        raise ValueError("URL fragments are not allowed")
    return url


def human_size(num) -> str:
    """Format a byte count using binary units (KiB, MiB, GiB, ...)."""
    if isinstance(num, bool) or not isinstance(num, (int, float)) or not math.isfinite(num) or num < 0:
        return "Unknown"
    if num < 1024:
        return f"{int(num)} B"
    value = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            if unit == "B":
                return f"{int(value)} B"
            text = f"{value:.1f}"
            if text.endswith(".0"):
                text = text[:-2]
            return f"{text} {unit}"
        value /= 1024
    return "Unknown"


def tracker_summary(row: dict) -> str:
    """Format tracker scrape summary strictly separately from peer coverage."""
    report = row.get("report")
    scrape = report.get("tracker_scrape") if isinstance(report, dict) else None
    if not isinstance(scrape, dict):
        return "Tracker: none listed"
    attempted = scrape.get("attempted", 0)
    responded = scrape.get("responded", 0)
    if type(attempted) is not int or attempted <= 0:
        return "Tracker: none listed"
    if type(responded) is int and responded > 0:
        best_seeders = scrape.get("best_seeders", 0)
        best_leechers = scrape.get("best_leechers", 0)
        return f"Tracker: {best_seeders} seed / {best_leechers} leech ({responded}/{attempted})"
    return "Tracker: no reply"


def provider_number(row: dict, field: str) -> int:
    value = row.get(field)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else -1


def provider_error(row: dict) -> bool:
    """Recognize Jackett's diagnostic pseudo-result without hiding movie titles."""
    return (
        row.get("fileName", "").startswith("Jackett:")
        and "error" in row["fileName"].lower()
        and provider_number(row, "fileSize") < 0
        and provider_number(row, "nbSeeders") < 0
    )


def provider_fields(row: dict) -> dict:
    fields = (
        "fileName",
        "fileUrl",
        "fileSize",
        "nbSeeders",
        "nbLeechers",
        "siteUrl",
        "engineName",
        "descrLink",
        "provider_observed_at",
        "provider_selected_at",
    )
    return {key: row[key] for key in fields if key in row}


def rank(row: dict):
    """Exact rank key: (verified_ok, coverage, complete_copies, active_peers)."""
    report = row["report"]
    s = report["sample"]
    coverage = Fraction(s["Covered"], report["pieces"]) if s["Maps"] and report["pieces"] else -1
    verified_ok = row.get("trial", {}).get("Status") == "piece verified"
    return (verified_ok, coverage, s["Complete"], s["Active"])


def completion_leaders(rows: list[dict]) -> list[dict]:
    full = [row for row in rows if "report" in row and rank(row)[1] == 1]
    if not full:
        return []
    copies = max(row["report"]["sample"]["Complete"] for row in full)
    return [row for row in full if row["report"]["sample"]["Complete"] == copies]


def recommendation(rows: list[dict]) -> str:
    verified = [
        row["fileName"] + (f' (from {row["trial"]["Source"]})' if row["trial"].get("Source") else "")
        for row in rows
        if "report" in row and rank(row)[0]
    ]
    untested = [row["fileName"] for row in rows if "report" in row and "trial" not in row]
    attempted = [row["fileName"] for row in rows if "trial" in row and not rank(row)[0]]
    leaders = completion_leaders(rows)
    finish = "Completion coverage is incomplete in this sample"
    if len(leaders) == 1:
        finish = leaders[0]["fileName"] + " (all pieces advertised in this sample)"
    elif leaders:
        finish = (
            ", ".join(row["fileName"] for row in leaders)
            + " (equally supported · all pieces advertised in each sample)"
        )
    elif not any(row.get("report", {}).get("sample", {}).get("Maps", 0) for row in rows):
        finish = "Coverage unknown · no sampled peer supplied a usable piece map"
    transfer = "Checker received one valid piece · " + ", ".join(verified) if verified else "No verified transfer yet"
    return (
        transfer
        + ("\nTransfer untested · " + ", ".join(untested) if untested else "")
        + ("\nTried, inconclusive · " + ", ".join(attempted) if attempted else "")
        + "\nStrongest evidence of finishing · " + finish
    )


def evidence(row: dict) -> tuple[str, str]:
    availability = row.get("error", "")
    if "report" in row:
        r = row["report"]
        s = r["sample"]
        availability = f'{s["Covered"]}/{r["pieces"]} pieces advertised' if s["Maps"] else "coverage unknown"
        availability += f', {s["Complete"]} reported complete, {s["Active"]}/{s["Checked"]} answered'
        if s["Maps"] and "Singles" in s:
            availability += f', {s["Singles"]} pieces advertised by only one sampled peer'
        if r.get("nodes_contacted", 0) > 0 and r.get("dht_responses") == 0:
            availability += " · discovery received no replies"
    transfer = "Awaiting verification"
    if "report" in row:
        if row["report"].get("eligible_trial_pieces") == 0:
            transfer = "Trial unavailable · every piece exceeds 4 MiB"
        elif row["report"].get("pieces") == 0:
            transfer = "Awaiting metadata"
    if "trial" in row:
        t = row["trial"]
        source = f' from {t["Source"]}' if t.get("Source") else ""
        transfer = (
            f'{t["Status"]}{source} in {t["Milliseconds"]/1000:.1f}s '
            f'({t["Requested"]} bytes requested) {t["Detail"]}'
        )
        if "Received" in t:
            transfer += f' · {t["Received"]} payload bytes received'
    return transfer, availability


def metadata_details(row: dict) -> str:
    report = row.get("report", {})
    if not report.get("files"):
        raise ValueError("Compare this result and retrieve its metadata to inspect the files.")
    lines = [
        report.get("metadata_name", ""),
        f'Total files {report["file_count"]} · Total size {report["size"]} bytes',
        f'Piece length {report["piece_length"]} bytes',
        f'{report["eligible_trial_pieces"]} pieces fit the verification limit',
        "",
    ]
    lines.extend(f'{file["path"]} ({file["length"]} bytes)' for file in report["files"])
    if report["file_count"] > len(report["files"]):
        lines.append(f'Showing {len(report["files"])} of {report["file_count"]} files.')
    if row.get("sources"):
        lines.extend(["", "Original search results"])
        lines.extend(f'{source.get("fileName","")} · {source.get("fileUrl","")}' for source in row["sources"])
    return "\n".join(lines)


def trial_candidates(ordered: list[dict]) -> list[dict]:
    return [
        row
        for row in ordered
        if row["report"].get("eligible_trial_pieces") != 0 and row["report"].get("pieces", 0) > 0
    ][:2]


def merged_metadata(row: dict) -> bytes:
    torrents = [row["_torrent_bytes"]] if row.get("_torrent_bytes") is not None else []
    for raw in row.get("_torrent_sources", []):
        if raw not in torrents:
            torrents.append(raw)
    magnets = list(
        dict.fromkeys(
            source["fileUrl"]
            for source in [row, *row.get("sources", [])]
            if normalize_url_scheme(source.get("fileUrl", "")) == "magnet"
        )
    )
    request = {
        "Hash": row["report"]["hash"],
        "Torrents": [base64.b64encode(raw).decode("ascii") for raw in torrents],
        "Magnets": magnets,
    }
    result = subprocess.run(
        [str(paths.EXE), "-merge-metadata"],
        input=json.dumps(request).encode(),
        capture_output=True,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip() or "Cannot merge torrent sources")
    return result.stdout


def add_result(client, row: dict, **fields):
    if row.get("_torrent_bytes") is not None:
        metadata = merged_metadata(row) if "report" in row else row["_torrent_bytes"]
        return client.add_metadata(metadata, **fields)
    if "report" in row and normalize_url_scheme(row.get("fileUrl", "")) != "magnet":
        raise ValueError("Checked torrent metadata is unavailable. Compare this result again.")
    magnet = merged_metadata(row).decode("utf-8") if "report" in row else row["fileUrl"]
    validate_safe_url(magnet, ("https", "magnet"))
    return client.call("torrents/add", urls=magnet, **fields)
