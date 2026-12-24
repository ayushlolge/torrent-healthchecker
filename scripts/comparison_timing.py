"""Measure one and five candidate comparisons with controlled delays or saved search rows."""
import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from thc.qbt_client import Client
from thc.worker_client import close_proc as close, compare_candidates


def run(selected, guard, worker=None):
    measurements = []
    for count in sorted({1, len(selected)}):
        for workers in (1, 3):
            result, metrics = compare_candidates(selected[:count], guard, workers=workers, worker=worker)
            try:
                metrics["ranked_hashes"] = [r["report"]["hash"] for r in result if "report" in r]
                measurements.append(metrics)
            finally:
                for row in result:
                    if "process" in row:
                        close(row["process"])
    return measurements


def controlled():
    def prepare(row, folder, index):
        time.sleep(.05)
        return [str(index)], str(index)

    def sample(row, args):
        time.sleep(.3)
        process = Mock()
        process.poll.return_value = 0
        return dict(row, process=process, report={"hash": args[0], "pieces": 4,
            "sample": {"Checked": 8, "Active": 2, "Maps": 1, "Complete": 1, "Covered": 4}})

    worker = Mock(spec=["start_session", "close"])
    worker.start_session.side_effect = sample
    with patch("thc.worker_client.prepare_candidate", side_effect=prepare):
        return run([{"fileName": str(i)} for i in range(5)], lambda: None, worker=worker)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", help="JSON array of up to five acceptable public search results")
    args = parser.parse_args()
    if args.candidates:
        from pathlib import Path
        selected = json.loads(Path(args.candidates).read_text(encoding="utf-8-sig"))
        if isinstance(selected,dict):
            selected=selected.get("candidates")
        if not isinstance(selected, list) or not 1 <= len(selected) <= 5:
            parser.error("Expected an array of one to five search rows")
        client = Client(os.environ.get("QBT_PORT", "8080"))
        try:
            client.call("app/version")
        except HTTPError:
            client.call("auth/login", username=input("Web UI username: "), password=getpass.getpass())
        measured = run(selected, client.check_network)
        mode = "live sampling, sequential run precedes concurrent run"
    else:
        measured = controlled()
        mode = "controlled 50 ms preparation and 300 ms sample per candidate"
    print(json.dumps({"mode": mode, "comparisons": measured}, indent=2))


if __name__ == "__main__":
    main()
