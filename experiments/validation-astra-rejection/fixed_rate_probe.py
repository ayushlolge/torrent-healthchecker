"""Fixed-hash native transport diagnostic using owned qBittorrent profiles."""
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from companion import prepare_candidate
from field_reference import observe
import live_smoke

OUT = Path(__file__).resolve().parent
case = json.loads((ROOT / "review-c-debian-2026-12-02.json").read_text())
row = case["candidates"][0]
expected = row["expected_info_hash"]


def fixed_reference(client, case, policy, folder, reference_rate):
    # Main supplies an isolated empty client and the saved network guard.
    with tempfile.TemporaryDirectory() as temporary:
        args, key = prepare_candidate(row, temporary, 0)
        if key != expected:
            raise ValueError("Official metadata identity changed")
        pinned = dict(row, _torrent_bytes=Path(args[args.index("-torrent")+1]).read_bytes())
        started = time.monotonic()
        result = observe(client, [pinned], [key], folder, decision_started=started,
                         rate=reference_rate)[key]
    return dict(result, hash=key, reference_rate_bytes_per_second=reference_rate,
                reference_window_seconds=40, check_payload_requested=0,
                diagnostic="fixed hash native rate comparison")


if __name__ == "__main__":
    results = []
    # Pair two reverses rate order. Both profiles receive identical warm-up.
    for index, rate in enumerate((32768, 1048576, 1048576, 32768)):
        with patch("benchmark.time_workflow", side_effect=fixed_reference):
            result = live_smoke.main(workflow=(case, "fixed reference"),
                                     workflow_rate=rate, workflow_warmup=10)
        result.update(order=index+1, pair=index//2+1)
        results.append(result)
        (OUT / "fixed-rate-results.json").write_text(json.dumps(results, indent=2))
        print(json.dumps({key:result.get(key) for key in
            ("order", "hash", "reference_rate_bytes_per_second", "native_observation",
             "first_payload_seconds", "decision_to_first_piece_seconds",
             "downloaded_bytes", "last_piece_state_counts")}), flush=True)
