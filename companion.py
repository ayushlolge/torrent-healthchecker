"""Local qBittorrent search and one-piece comparison. Python standard library only."""
from __future__ import annotations

import json
import os
import queue
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlsplit

from thc.paths import EXE, METADATA_CACHE, ROOT
from thc.qbt_client import AuthError, Client, NoRedirect, add_message, validate_port
from thc.ranking import (
    add_result,
    completion_leaders,
    evidence,
    human_size,
    merged_metadata,
    metadata_details,
    normalize_url_scheme,
    provider_error,
    provider_fields,
    provider_number,
    rank,
    recommendation,
    tracker_summary,
    trial_candidates,
)
from thc.shortlist import comparison_input, observation_age, read_shortlist, write_shortlist
from thc.worker_client import (
    CheckerWorker,
    ComparisonGroup,
    WorkerTrial,
    close_proc as close,
    compare_candidates,
    merge_metadata,
    prepare_candidate,
    verify_best,
)


class Window:
    def __init__(self, root):
        self.root = root
        root.title("Torrent HealthChecker")
        self.client = Client(os.environ.get("QBT_PORT", "8080"))
        self.rows = []
        self.row_choices = []
        self.choices = set()
        self.sessions = []
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.used = False
        self.metrics = None
        self.shortlist = None
        self.shortlist_path = None
        self.worker = CheckerWorker(EXE)
        self.query = ttk.Entry(root, width=55)
        self.query.pack(fill="x")
        bar = ttk.Frame(root)
        bar.pack(fill="x")
        for text, action in [("Search", self.search), ("Compare selected", self.compare),
                             ("Verify best match", self.verify), ("Add selected stopped", self.add),
                             ("Inspect files", self.inspect_files),("Save comparison", self.save_comparison)]:
            ttk.Button(bar, text=text, command=action).pack(side="left")
        shortlist_bar = ttk.Frame(root)
        shortlist_bar.pack(fill="x")
        for text, action in [("Save shortlist", self.save_shortlist), ("Open shortlist", self.open_shortlist),
                             ("Recheck alternatives", self.recheck_alternatives)]:
            ttk.Button(shortlist_bar, text=text, command=action).pack(side="left")
        self.shortlist_status = tk.StringVar()
        ttk.Label(shortlist_bar, textvariable=self.shortlist_status).pack(side="left", padx=6)
        selection_bar = ttk.Frame(root)
        selection_bar.pack(fill="x", pady=4)
        self.selection_count = tk.StringVar(value="0 / 5 selected")
        ttk.Label(selection_bar, textvariable=self.selection_count).pack(side="left", padx=6)
        ttk.Button(selection_bar, text="Clear selection", command=self.clear_selection).pack(side="left", padx=6)
        ttk.Label(selection_bar, text="Click rows to check or uncheck · Arrow keys and Space also work").pack(side="left", padx=6)
        self.decision = tk.StringVar()
        ttk.Label(root, textvariable=self.decision, wraplength=1050).pack(fill="x", padx=6)
        self.table = ttk.Treeview(root, columns=("chosen","name","size","seeds","source","link","transfer","availability"),
                                  show="headings", selectmode="none")
        for col, name, width in zip(self.table["columns"], ("Select","Original name","Bytes","Listed seeds",
                "Provider","Original link","Observed transfer","Completion evidence"), (52,190,80,80,110,160,260,390)):
            self.table.heading(col, text=name)
            self.table.column(col, width=width)
        self.table.column("chosen", width=52, minwidth=52, stretch=False, anchor="center")
        self.table.bind("<Button-1>", self.click_selection)
        self.table.bind("<Double-1>", lambda event: "break")
        self.table.bind("<space>", self.keyboard_selection)
        self.table.bind("<Up>", lambda event: self.move_focus(-1))
        self.table.bind("<Down>", lambda event: self.move_focus(1))
        self.table.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(root,orient="horizontal",command=self.table.xview)
        self.table.configure(xscrollcommand=scroll.set)
        scroll.pack(fill="x")
        self.status = tk.StringVar(value="Search your installed providers, then select up to five acceptable alternatives.")
        ttk.Label(root, textvariable=self.status, wraplength=950).pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def quit(self):
        if self.busy:
            self.status.set("A bounded check is running. Close after it finishes.")
            return
        self.clear()
        self.worker.close()
        self.pool.shutdown()
        self.root.destroy()

    def clear(self):
        self.decision.set("")
        for row in self.sessions:
            if row["process"].poll() is None:
                close(row["process"])
        self.sessions = []
        self.used = False
        self.metrics = None

    def check_network(self):
        try:
            self.client.check_network()
        except Exception:
            self.worker.close()
            raise

    def run(self, label, task, finish, progress=None):
        self.busy = True
        self.status.set(label)
        job = self.pool.submit(task)
        def poll():
            if progress:
                progress()
            if not job.done():
                self.root.after(120, poll)
                return
            self.busy = False
            try:
                finish(job.result())
            except Exception as exc:
                self.status.set(str(exc))
        poll()

    def render(self, rows):
        focused = self.table.focus()
        focused_key = self.row_choices[int(focused)] if focused else None
        self.rows = rows
        self.row_choices = self.choice_keys(rows)
        self.table.delete(*self.table.get_children())
        for i, row in enumerate(rows):
            transfer, availability = evidence(row)
            seeds = provider_number(row, "nbSeeders")
            seeds = seeds if seeds >= 0 else "Unknown"
            if row.get("provider_observed_at"):
                seeds = f"{seeds} · {observation_age(row['provider_observed_at'])}"
            if "previous_observation" in row:
                previous = row["previous_observation"]
                age = observation_age(previous.get("checked_at"))
                transfer = f"Previous check {age} · {previous.get('transfer', 'No transfer observation')}"
                availability = f"Previous check · {previous.get('availability', 'Coverage unknown')}"
            self.table.insert("", "end", iid=str(i), values=("☐", row["fileName"], provider_number(row, "fileSize") if provider_number(row, "fileSize")>=0 else row.get("report",{}).get("size","Unknown"),
                              seeds,row["siteUrl"],row["fileUrl"],transfer,availability))
            if self.row_choices[i] == focused_key:
                self.table.focus(str(i))
        if not self.busy:
            self.choices.intersection_update(self.row_choices)
        self.refresh_selection()

    @staticmethod
    def choice_keys(rows):
        occurrences = {}
        keys = []
        for row in rows:
            key = row["fileUrl"], row["fileName"], row.get("siteUrl", "")
            ordinal = occurrences.get(key, 0)
            occurrences[key] = ordinal + 1
            keys.append((*key, ordinal))
        return keys

    def refresh_selection(self):
        selected = []
        for i, key in enumerate(self.row_choices):
            checked = key in self.choices
            self.table.set(str(i), "chosen", "☑" if checked else "☐")
            if checked:
                selected.append(str(i))
        self.table.selection_set(selected)
        self.selection_count.set(f"{len(selected)} / 5 selected")

    def toggle_selection(self, item):
        if self.busy or not item:
            return
        key = self.row_choices[int(item)]
        if key in self.choices:
            self.choices.remove(key)
        elif len(self.choices) < 5:
            self.choices.add(key)
        else:
            self.status.set("Five torrents are already selected. Uncheck one to choose another.")
            return
        self.refresh_selection()

    def click_selection(self, event):
        if self.table.identify_region(event.x, event.y) != "cell":
            return
        item = self.table.identify_row(event.y)
        self.table.focus_set()
        self.table.focus(item)
        self.toggle_selection(item)
        return "break"

    def keyboard_selection(self, event):
        self.toggle_selection(self.table.focus())
        return "break"

    def move_focus(self, direction):
        items = self.table.get_children()
        if items:
            focused = self.table.focus()
            position = items.index(focused) + direction if focused in items else (0 if direction > 0 else len(items)-1)
            item = items[max(0, min(position, len(items)-1))]
            self.table.focus(item)
            self.table.see(item)
        return "break"

    def clear_selection(self):
        if not self.busy:
            self.choices.clear()
            self.refresh_selection()

    def search(self):
        query = self.query.get().strip()
        if self.busy or not query:
            return
        self.clear()
        self.shortlist = self.shortlist_path = None
        self.shortlist_status.set("")
        def ready(rows):
            captured = datetime.now(timezone.utc).isoformat()
            rows = [dict(row, provider_observed_at=captured) for row in rows]
            warnings = sum(provider_error(row) for row in rows)
            rows = [row for row in rows if not provider_error(row)]
            self.choices.clear()
            self.render(rows)
            self.status.set(f"{len(rows)} results shown. Select one to five acceptable alternatives.")
            if warnings:
                self.status.set(self.status.get()+" Jackett needs configuration; its error row was excluded.")
        try:
            self.client.call("app/version")
        except Exception:
            user = simpledialog.askstring("Local qBittorrent Web UI","Username")
            if user is None:
                return
            password = simpledialog.askstring("Local qBittorrent Web UI","Password",show="*")
            if password is None:
                return
            try:
                if self.client.call("auth/login",username=user,password=password).strip() not in (b"",b"Ok."):
                    raise ValueError("Login failed")
            except Exception as exc:
                self.status.set(f"Local Web UI unavailable: {exc}")
                return
        self.run("Searching installed providers…",lambda:self.client.search(query),ready)

    def compare(self):
        if self.busy:
            return
        selected = [{k:v for k,v in self.rows[int(i)].items() if k not in ("error","trial","process","report")}
                    for i in self.table.selection()]
        if not 1 <= len(selected) <= 5:
            self.status.set("Select one to five rows.")
            return
        captured = datetime.now(timezone.utc).isoformat()
        selected = [dict(row, provider_selected_at=captured) for row in selected]
        self.clear()
        updates = queue.Queue()
        display_started = time.monotonic()
        first_visible = None

        def progress():
            nonlocal first_visible
            while not updates.empty():
                rows, completed, total = updates.get_nowait()
                self.render(rows)
                if first_visible is None:
                    first_visible = round((time.monotonic() - display_started) * 1000)
                self.status.set(f"{completed} of {total} checked. Ranking is provisional.")

        def ready(result):
            rows, self.metrics = result
            checked_at = datetime.now(timezone.utc).isoformat()
            for row in rows:
                row["checked_at"] = checked_at
            self.sessions = [r for r in rows if "process" in r]
            self.decision.set(recommendation(self.sessions))
            self.render(rows)
            self.update_shortlist()
            visible_ms = round((time.monotonic() - display_started) * 1000)
            self.metrics["first_visible_ms"] = first_visible if first_visible is not None else visible_ms
            self.metrics["final_visible_ms"] = visible_ms
            self.status.set(f"Comparison complete in {visible_ms / 1000:.1f}s. "
                            f"First results shown in {self.metrics['first_visible_ms'] / 1000:.1f}s. "
                            "Verify best match checks one piece.")
        self.run("Preparing selected torrents…",
                 lambda: compare_candidates(selected, self.check_network,
                                             lambda *event: updates.put(event), worker=self.worker), ready, progress)

    def verify(self):
        if self.busy or self.used or not self.sessions:
            return
        if not trial_candidates(self.sessions):
            self.status.set("Trial unavailable. None of the compared results has a known piece within 4 MiB.")
            return
        self.used = True
        started = time.monotonic()
        def ready(_):
            for row in self.sessions:
                row["checked_at"] = datetime.now(timezone.utc).isoformat()
            self.decision.set(recommendation(self.sessions))
            self.render(sorted(self.sessions,key=rank,reverse=True)+[r for r in self.rows if "error" in r])
            self.update_shortlist()
            elapsed = round((time.monotonic() - started) * 1000)
            trials = [r["trial"] for r in self.sessions if "trial" in r]
            if self.metrics is not None:
                self.metrics["verification_ms"] = elapsed
                self.metrics["inconclusive_trials"] = sum(t["Status"] == "inconclusive" for t in trials)
                self.metrics["first_verified_ms"] = (self.metrics.get("final_visible_ms", self.metrics["ranking_ms"]) + elapsed
                    if any(t["Status"] == "piece verified" for t in trials) else None)
            self.status.set(f"Verification finished in {elapsed / 1000:.1f}s. Select the result you want to add.")
        self.run("Verifying one advertised piece…",lambda:verify_best(self.sessions,self.check_network),ready)

    def add(self):
        selection = self.table.selection()
        if self.busy or len(selection)!=1:
            if not self.busy:
                self.status.set("Check exactly one result to add. Use Clear selection to start again.")
            return
        row = self.rows[int(selection[0])]
        if urlsplit(row["fileUrl"]).scheme not in ("https","http","magnet"):
            self.status.set("Unsupported download link.")
            return
        def ready(result):
            if self.shortlist is not None and add_message(result) != "qBittorrent declined the result.":
                self.shortlist["chosen"] = {"fileName":row["fileName"], "fileUrl":row["fileUrl"],
                    "hash":row.get("report", {}).get("hash"), "added_at":datetime.now(timezone.utc).isoformat()}
                self.update_shortlist()
            self.status.set(add_message(result))
        self.run("Adding selected result…",lambda:add_result(self.client, row, stopped="true"), ready)

    def save_shortlist(self):
        if self.busy:
            return
        selected = [self.rows[int(i)] for i in self.table.selection()]
        rows = selected if len(selected) >= 2 else self.rows if self.shortlist else selected
        if not 2 <= len(rows) <= 5:
            self.status.set("Check two to five acceptable releases to save a shortlist.")
            return
        destination = filedialog.asksaveasfilename(parent=self.root, title="Save shortlist",
            defaultextension=".json", initialfile="torrent-shortlist.json")
        if not destination:
            return
        case = comparison_input(rows, self.query.get())
        case.update(shortlist_version=1, chosen=self.shortlist.get("chosen") if self.shortlist else None)
        for row, observation in zip(rows, case["observations"]):
            observation.update(row.get("previous_observation", {}))
            if "checked_at" in row:
                transfer, availability = evidence(row)
                observation.update(checked_at=row["checked_at"], transfer=transfer, availability=availability)
        try:
            write_shortlist(destination, case)
        except OSError as exc:
            self.status.set(str(exc))
            return
        self.shortlist, self.shortlist_path = case, destination
        self.show_shortlist()
        self.status.set("Shortlist saved. Checks and your next choice will update this file.")

    def show_shortlist(self):
        chosen = self.shortlist.get("chosen")
        self.shortlist_status.set("Chosen · " + chosen["fileName"] if chosen else "No release chosen yet")

    def open_shortlist(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title="Open shortlist", filetypes=[("Shortlist", "*.json")])
        if not path:
            return
        try:
            case, rows = read_shortlist(path)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.status.set(str(exc))
            return
        self.clear()
        self.shortlist, self.shortlist_path = case, path
        self.query.delete(0, "end")
        self.query.insert(0, case.get("query", ""))
        self.choices = set(self.choice_keys(rows))
        self.render(rows)
        self.show_shortlist()
        self.status.set("Saved observations shown. Recheck alternatives for fresh evidence.")

    def recheck_alternatives(self):
        if self.busy or self.shortlist is None:
            return
        rows = [dict(candidate, previous_observation=observation)
                for candidate, observation in zip(self.shortlist["candidates"], self.shortlist["observations"])]
        self.render(rows)
        self.choices = set(self.row_choices)
        self.refresh_selection()
        self.compare()

    def update_shortlist(self):
        if self.shortlist is None:
            return
        for row in self.rows:
            if "checked_at" not in row:
                continue
            transfer, availability = evidence(row)
            for index, candidate in enumerate(self.shortlist["candidates"]):
                links = [row["fileUrl"]] + [source["fileUrl"] for source in row.get("sources", [])]
                if candidate["fileUrl"] in links:
                    self.shortlist["observations"][index] = {
                        key:row[key] for key in ("report", "trial", "error", "checked_at") if key in row}
                    self.shortlist["observations"][index].update(transfer=transfer, availability=availability)
        try:
            write_shortlist(self.shortlist_path, self.shortlist)
            self.show_shortlist()
        except OSError as exc:
            self.shortlist_status.set(f"Shortlist could not be saved · {exc}")
            self.status.set(f"Could not update shortlist · {exc}")

    def save_comparison(self):
        if self.busy:
            return
        selected = self.table.selection()
        rows = [self.rows[int(i)] for i in selected] if selected else self.rows if self.sessions else []
        try:
            case = comparison_input(rows, self.query.get())
            destination = filedialog.asksaveasfilename(parent=self.root, title="Save comparison",
                defaultextension=".json", initialfile="torrent-comparison.json",
                filetypes=[("Comparison data", "*.json")])
            if destination:
                Path(destination).write_text(json.dumps(case, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
                self.status.set("Comparison saved with original links, seed estimates and observations.")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def inspect_files(self):
        selected=self.table.selection()
        if self.busy or len(selected)!=1:
            self.status.set("Select one result to inspect its files.")
            return
        try:
            messagebox.showinfo("Torrent files",metadata_details(self.rows[int(selected[0])]),parent=self.root)
        except ValueError as exc:
            self.status.set(str(exc))


if __name__ == "__main__":
    root = tk.Tk()
    Window(root)
    root.mainloop()








