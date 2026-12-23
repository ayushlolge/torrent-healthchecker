"""Exercise the shortlist against an owned qBittorrent profile."""
import json
from pathlib import Path
import sys
import time
import tkinter as tk
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from companion import Window
import live_smoke

OUT = Path(__file__).resolve().parent


def exercise(client, case, policy, folder, reference_rate):
    case = json.loads((OUT/"case.json").read_text())
    root = tk.Tk()
    root.withdraw()
    window = Window(root)
    window.client = client
    saved = OUT/"ui-shortlist.json"
    def settle():
        deadline = time.monotonic()+90
        while window.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(.02)
        if window.busy:
            raise RuntimeError("Shortlist operation did not finish")
    try:
        window.query.insert(0, case["query"])
        window.render(case["candidates"])
        window.choices = set(window.row_choices)
        window.refresh_selection()
        with patch("companion.filedialog.asksaveasfilename", return_value=str(saved)):
            window.save_shortlist()
        with patch("companion.filedialog.askopenfilename", return_value=str(saved)):
            window.open_shortlist()
        assert len(window.rows) == 2 and not window.sessions
        window.recheck_alternatives()
        settle()
        assert len(window.sessions) == 2, window.status.get()
        window.clear_selection()
        window.toggle_selection("0")
        window.add()
        settle()
        native = json.loads(client.call("torrents/info"))
        assert len(native) == 1, native
        assert native[0]["state"] == "stoppedDL", native
        assert native[0]["downloaded"] == 0, native
        with patch("companion.filedialog.askopenfilename", return_value=str(saved)):
            window.open_shortlist()
        assert len(window.rows) == 2 and not window.sessions
        assert "Chosen" in window.shortlist_status.get()
        assert all("Previous check" in window.table.item(str(i), "values")[-2] for i in range(2))
        return {"passed":True, "saved_candidates":2, "chosen":window.shortlist["chosen"],
                "native_state":native[0]["state"], "native_downloaded_bytes":native[0]["downloaded"],
                "reopened_transfer_labels":[window.table.item(str(i), "values")[-2] for i in range(2)]}
    finally:
        window.clear()
        window.worker.close()
        window.pool.shutdown(wait=True)
        root.destroy()


with patch("benchmark.time_workflow", side_effect=exercise):
    result = live_smoke.main(workflow=({}, "shortlist-live"))
(OUT/"shortlist-live.json").write_text(json.dumps(result, indent=2))
print(json.dumps(result, indent=2))
