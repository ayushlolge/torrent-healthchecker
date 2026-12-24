"""GUI timing capture with a simulated standalone fixture and an explicit live mode."""
import argparse
import json
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(_ROOT), str(_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import companion


class FixtureTrial:
    def __init__(self):
        self.closed = False

    def poll(self):
        return 0 if self.closed else None

    def terminate(self):
        self.closed = True

    def communicate(self, data=None, timeout=None):
        if data == "verify\n":
            time.sleep(.2)
            self.closed = True
            return json.dumps({"Status":"piece verified", "Source":"simulated fixture",
                "Detail":"UI measurement only", "Requested":16384, "Received":16384,
                "Milliseconds":200}), ""
        return "", ""


class FixtureWorker:
    def start_session(self, row, args):
        time.sleep(.3)
        return dict(row, process=FixtureTrial(), report={"hash":row["fileUrl"], "pieces":4,
            "sample":{"Checked":8, "Active":2, "Maps":1, "Complete":1, "Covered":4, "Singles":4}})

    def close(self):
        pass


def capture(window, destination, mode, count, live=False):
    previous = None
    def record():
        nonlocal previous
        if window.metrics is not None:
            report={"mode":mode, "candidates":count, "network_accuracy_evidence":live,
                "comparative_accuracy_benchmark":False,
                "metrics":window.metrics,
                "observations":[{key:row[key] for key in ("fileName","fileUrl","report","trial","error") if key in row}
                                for row in window.rows]}
            content=json.dumps(report,indent=2)+"\n"
            if content != previous:
                Path(destination).write_text(content,encoding="utf-8")
                previous = content
        window.root.after(100,record)
    window.root.after(100,record)


def run_live(client, case, destination):
    rows=case["candidates"]
    if len(rows) not in (1,5) or not destination:
        raise ValueError("Live UI measurement requires one or five candidates and an output path")
    root=tk.Tk()
    window=companion.Window(root)
    window.client=client
    root.title(f"Torrent HealthChecker - Live {len(rows)}-candidate timing")
    root.geometry("1200x520")
    window.query.insert(0,case.get("query",""))
    for frame in root.winfo_children():
        for child in frame.winfo_children():
            if isinstance(child,ttk.Button) and child.cget("text") in ("Search","Add selected stopped"):
                child.configure(state="disabled")
    window.render(rows)
    window.status.set("Live timing study. Check all rows, Compare selected, then Verify best match for a bounded piece trial.")
    capture(window,destination,"Live public samples and bounded verification using the actual checker",len(rows),live=True)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, choices=(1,5), required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    def prepare(row, folder, index):
        time.sleep(.05)
        return ["-magnet",row["fileUrl"]],row["fileUrl"]

    import thc.worker_client
    original_worker_prepare = thc.worker_client.prepare_candidate
    has_companion_prepare = hasattr(companion, "prepare_candidate")
    original_companion_prepare = getattr(companion, "prepare_candidate", None)
    thc.worker_client.prepare_candidate = prepare
    if has_companion_prepare:
        companion.prepare_candidate = prepare
    try:
        root = tk.Tk()
        window = companion.Window(root)
        window.worker = FixtureWorker()
        window.client.check_network = lambda: None
        root.title(f"Torrent HealthChecker - {args.count}-candidate timing fixture")
        root.geometry("1200x520")
        # Expose only the actions measured by this fixture.
        for frame in root.winfo_children():
            for child in frame.winfo_children():
                if isinstance(child, ttk.Button) and child.cget("text") not in (
                        "Compare selected", "Verify best match", "Clear selection"):
                    child.configure(state="disabled")
        window.render([dict(fileName=f"Simulated candidate {i+1}", fileUrl=f"fixture:{i}",
            fileSize=65536, nbSeeders=10-i, siteUrl="Simulated observations") for i in range(args.count)])
        window.status.set("Timing fixture only. Check all rows, Compare selected, then Verify best match. No network requests.")
        capture(window,args.output,"GUI with simulated 50 ms preparation, 300 ms sampling, 200 ms verification",args.count)
        root.mainloop()
    finally:
        thc.worker_client.prepare_candidate = original_worker_prepare
        if has_companion_prepare:
            companion.prepare_candidate = original_companion_prepare


if __name__ == "__main__":
    main()
