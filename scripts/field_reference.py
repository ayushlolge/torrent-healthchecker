"""Independent reference download for field pairs in an isolated qBittorrent profile."""
import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.ranking import add_result

REFERENCE_RATE = 32768
REFERENCE_WINDOW = 40


def reference_budget_issue(reports, window=REFERENCE_WINDOW, rate=REFERENCE_RATE):
    """Identify samples whose smallest full piece exceeds the nominal test budget."""
    constrained=[]
    for report in reports:
        length=report.get("piece_length",0)
        count=report.get("pieces",0)
        total=report.get("size",0)
        if length>0 and count>0 and total>0:
            smallest=min(length,total-(count-1)*length)
            if smallest>rate*window:
                constrained.append({"hash":report["hash"],"smallest_piece_bytes":smallest})
    if constrained:
        return {"reason":"Reference payload budget is smaller than a complete piece",
                "rate_bytes_per_second":rate,"window_seconds":window,
                "nominal_payload_budget_per_candidate":rate*window,"candidates":constrained}
    return None


def observe(client, selected, hashes, folder, *, complete=False, window=REFERENCE_WINDOW, decision_started=None, submission=None, rate=REFERENCE_RATE):
    if not isinstance(rate, int) or rate <= 0:
        raise ValueError("Expected a positive reference rate")
    if not 1<=len(hashes)<=5 or len(set(hashes))!=len(hashes) or len(selected)!=len(hashes):
        raise ValueError("Expected one to five matching rows with distinct hashes")
    # The caller owns an empty test profile. Never manipulate an existing download.
    if json.loads(client.call("torrents/info")):
        raise ValueError("Reference test requires an empty temporary profile")
    client.check_network()
    origin = decision_started if decision_started is not None else time.monotonic()
    folder = Path(folder)
    observed = {key: {"first_piece_seconds": None, "completed_seconds": None}
                for key in hashes}
    for index, (row,key) in enumerate(zip(selected,hashes)):
        observed[key].update(submission_seconds=round(time.monotonic()-origin,3),
            first_connected_seconds=None, first_payload_seconds=None, downloaded_bytes=None,
            telemetry_samples=0, connection_samples=0, peer_list_samples=0, peer_list_errors=0,
            telemetry_error=None, peer_list_error=None, observed_transports=[],
            helper_source=row.get("trial", {}).get("Source"),
            helper_peer=row.get("trial", {}).get("Peer"), helper_peer_match="unknown",
            polling_interval_seconds=.25)
        add_result(client, row, stopped="true", dlLimit=rate, savepath=str(folder / str(index)))
        if submission is not None:
            submission["reference_submitted"] = True
    joined = "|".join(hashes)
    expected_hashes = {h.lower() for h in hashes}
    for _ in range(40):
        items = json.loads(client.call("torrents/info",hashes=joined))
        if {item["hash"].lower() for item in items} == expected_hashes and all(
            item["state"]=="stoppedDL" and item["completed"]==0 and item["dl_limit"]==rate
            for item in items):
            break
        time.sleep(.25)
    else:
        raise RuntimeError(f"Could not stage expected {len(hashes)} matching torrent(s) stopped")
    if complete:
        if any(
            not isinstance(item.get("total_size"), int)
            or isinstance(item.get("total_size"), bool)
            or item["total_size"] <= 0
            for item in items
        ):
            raise ValueError("Torrent metadata total size is unknown or empty")
        if any(item["total_size"] > 1 << 20 for item in items):
            raise ValueError("Completion fixtures must be at most 1 MiB each")
    client.check_network()
    started = time.monotonic()
    if decision_started is not None:
        for entry in observed.values():
            entry.update(decision_to_first_piece_seconds=None, decision_to_completion_seconds=None)
    for entry in observed.values():
        entry["native_start_seconds"] = round(started-origin,3)
    try:
        client.call("torrents/start",hashes=joined)
        pending = set(hashes)
        while pending and time.monotonic()-started < window:
            for key in tuple(pending):
                record_transport(client, key, observed[key], origin)
                pieces = json.loads(client.call("torrents/pieceStates",hash=key))
                observed[key]["last_piece_state_counts"] = {str(state):pieces.count(state) for state in set(pieces)}
                elapsed = time.monotonic()-started
                if 2 in pieces:
                    entry = observed[key]
                    if entry["first_piece_seconds"] is None:
                        entry["first_piece_seconds"] = round(elapsed,3)
                        if decision_started is not None:
                            entry["decision_to_first_piece_seconds"] = round(started-decision_started+elapsed,3)
                    if all(state==2 for state in pieces):
                        entry["completed_seconds"] = round(elapsed,3)
                        if decision_started is not None:
                            entry["decision_to_completion_seconds"] = round(started-decision_started+elapsed,3)
                    if not complete or entry["completed_seconds"] is not None:
                        client.call("torrents/stop",hashes=key)
                        pending.remove(key)
                if elapsed > window:
                    break
            if pending and time.monotonic()-started < window:
                time.sleep(.25)
    finally:
        client.call("torrents/stop",hashes=joined)
    for entry in observed.values():
        entry["native_observation"] = ("piece verified" if entry["first_piece_seconds"] is not None else
            "partial transfer" if entry["first_payload_seconds"] is not None else
            "peer connected; byte count unknown" if entry["first_connected_seconds"] is not None and entry["telemetry_samples"] == 0 else
            "connected with zero observed bytes" if entry["first_connected_seconds"] is not None else
            "telemetry unavailable" if entry["connection_samples"] == 0 else
            "peer-list probe failed" if entry["peer_list_errors"] > 0 and entry["peer_list_samples"] == 0 else
            "no observed connection")
    return observed



def record_transport(client, key, entry, origin):
    try:
        items = json.loads(client.call("torrents/info", hashes=key))
        if len(items) != 1 or items[0]["hash"].lower() != key.lower():
            raise ValueError("Expected the checked torrent in telemetry")
        current = items[0]
        elapsed = round(time.monotonic()-origin, 3)
        downloaded = current.get("downloaded")
        if isinstance(downloaded, int) and not isinstance(downloaded, bool) and downloaded >= 0:
            entry["downloaded_bytes"] = downloaded
            entry["telemetry_samples"] += 1
            if downloaded > 0 and entry["first_payload_seconds"] is None:
                entry["first_payload_seconds"] = elapsed
        else:
            entry["telemetry_error"] = "Native byte count unavailable"
        counts = [current.get("num_seeds"), current.get("num_leechs")]
        if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in counts):
            entry["connection_samples"] += 1
            if sum(counts) > 0 and entry["first_connected_seconds"] is None:
                entry["first_connected_seconds"] = elapsed
    except (OSError, ValueError, KeyError, TypeError) as exc:
        entry["telemetry_error"] = str(exc)
    try:
        peers = json.loads(client.call("sync/torrentPeers", hash=key, rid=0)).get("peers")
        if not isinstance(peers, dict):
            raise ValueError("Native peer list unavailable")
        elapsed = round(time.monotonic()-origin, 3)
        entry["connection_samples"] += 1
        entry["peer_list_samples"] += 1
        entry["observed_transports"] = sorted(set(entry["observed_transports"]) |
            {peer.get("connection", "unknown") for peer in peers.values()})
        if peers and entry["first_connected_seconds"] is None:
            entry["first_connected_seconds"] = elapsed
        if entry["helper_peer"]:
            if entry["helper_peer"] in peers:
                entry["helper_peer_match"] = "match"
            elif entry["helper_peer_match"] != "match":
                entry["helper_peer_match"] = "no match observed"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        entry["peer_list_errors"] += 1
        entry["peer_list_error"] = str(exc)

def decision_outcome(checker, listed, observations, seed_tie, metric="first_piece_seconds"):
    if seed_tie:
        return "equal listed counts"
    if metric not in ("first_piece_seconds","completed_seconds"):
        raise ValueError("Unknown reference metric")
    verb="completed" if metric=="completed_seconds" else "started"
    a = observations[checker][metric] is not None
    b = observations[listed][metric] is not None
    if not a and not b:
        return "neither selected result "+verb
    if checker == listed:
        return "same choice, "+verb
    if a and b:
        return "both selected results "+verb
    return "checker choice alone "+verb if a else "listed choice alone "+verb
