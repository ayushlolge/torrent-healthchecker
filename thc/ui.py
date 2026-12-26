"""Thin Tkinter desktop interface for Torrent HealthChecker."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, simpledialog, ttk

from . import paths
from .paths import EXE
from .qbt_client import AuthError, Client, add_message, validate_port
from .ranking import (
    add_result,
    evidence,
    human_size,
    provider_error,
    provider_number,
    rank,
    recommendation,
    tracker_summary,
    trial_candidates,
    validate_safe_url,
)
from .shortlist import comparison_input, observation_age, read_shortlist, write_shortlist
from .worker_client import CheckerWorker, close_proc as close, compare_candidates, verify_best

_UNSET = object()
_ORIGINALS = {
    "filedialog": filedialog,
    "simpledialog": simpledialog,
    "compare_candidates": compare_candidates,
    "add_result": add_result,
    "verify_best": verify_best,
}


def _resolve(name: str):
    """Resolve patchable UI/action hooks from thc.ui or companion."""
    current = globals()[name]
    original = _ORIGINALS[name]
    if current is not original:
        return current
    companion_mod = sys.modules.get("companion")
    if companion_mod is not None and hasattr(companion_mod, name):
        candidate = getattr(companion_mod, name)
        if candidate is not original:
            return candidate
    return current


_STALE_COMPARE_KEYS = frozenset({
    "error",
    "trial",
    "process",
    "report",
    "previous_observation",
    "checked_at",
    "metadata_warning",
    "status",
    "_torrent_bytes",
    "_torrent_sources",
    "sources",
})
_COLUMNS = ("chosen", "name", "size", "seeds", "source", "link", "tracker", "transfer", "availability")
_HEADINGS = (
    "Select",
    "Original name",
    "Size",
    "Listed seeds",
    "Provider",
    "Original link",
    "Tracker",
    "Observed transfer",
    "Peer coverage",
)
_WIDTHS = (48, 170, 72, 95, 90, 120, 140, 185, 210)


def _format_metadata_details(row: dict) -> str:
    report = row.get("report", {})
    if not report.get("files"):
        raise ValueError("Compare this result and retrieve its metadata to inspect the files.")
    lines = [
        report.get("metadata_name", ""),
        f'Total files {report["file_count"]} · Total size {human_size(report["size"])}',
        f'Piece length {human_size(report["piece_length"])}',
        f'{report["eligible_trial_pieces"]} pieces fit the verification limit',
        "",
    ]
    lines.extend(f'{file["path"]} ({human_size(file["length"])})' for file in report["files"])
    if report["file_count"] > len(report["files"]):
        lines.append(f'Showing {len(report["files"])} of {report["file_count"]} files.')
    if row.get("sources"):
        lines.extend(["", "Original search results"])
        lines.extend(f'{source.get("fileName", "")} · {source.get("fileUrl", "")}' for source in row["sources"])
    return "\n".join(lines)


class Window:
    def __init__(self, root):
        self.root = root
        root.title("Torrent HealthChecker")
        self._client_error = None
        try:
            self.client = Client(validate_port(os.environ.get("QBT_PORT", "8080")))
        except ValueError as exc:
            self.client = None
            self._client_error = str(exc)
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
        self.cancel_event = threading.Event()
        self._after_id = None
        self._action_buttons = []
        self._saved_button_states = []
        self.worker = CheckerWorker(EXE)
        try:
            paths.evict_metadata_cache(paths.metadata_cache_dir())
        except OSError:
            pass

        self.query = ttk.Entry(root, width=55)
        self.query.pack(fill="x")
        self.query.bind("<Return>", lambda event: self.search())

        bar = ttk.Frame(root)
        bar.pack(fill="x")
        for text, action in [
            ("Search", self.search),
            ("Compare selected", self.compare),
            ("Verify best match", self.verify),
            ("Add selected stopped", self.add),
            ("Inspect files", self.inspect_files),
            ("Save comparison", self.save_comparison),
        ]:
            button = ttk.Button(bar, text=text, command=action)
            button.pack(side="left")
            self._action_buttons.append(button)
        self.cancel_button = ttk.Button(bar, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="left", padx=(6, 0))

        shortlist_bar = ttk.Frame(root)
        shortlist_bar.pack(fill="x")
        for text, action in [
            ("Save shortlist", self.save_shortlist),
            ("Open shortlist", self.open_shortlist),
            ("Recheck alternatives", self.recheck_alternatives),
        ]:
            button = ttk.Button(shortlist_bar, text=text, command=action)
            button.pack(side="left")
            self._action_buttons.append(button)
        self.shortlist_status = tk.StringVar()
        ttk.Label(shortlist_bar, textvariable=self.shortlist_status).pack(side="left", padx=6)

        selection_bar = ttk.Frame(root)
        selection_bar.pack(fill="x", pady=4)
        self.selection_count = tk.StringVar(value="0 / 5 selected")
        ttk.Label(selection_bar, textvariable=self.selection_count).pack(side="left", padx=6)
        clear_button = ttk.Button(selection_bar, text="Clear selection", command=self.clear_selection)
        clear_button.pack(side="left", padx=6)
        self._action_buttons.append(clear_button)
        ttk.Label(
            selection_bar,
            text="Click rows to check or uncheck · Arrow keys and Space also work",
        ).pack(side="left", padx=6)

        self.decision = tk.StringVar()
        ttk.Label(root, textvariable=self.decision, wraplength=1050).pack(fill="x", padx=6)

        table_frame = ttk.Frame(root)
        table_frame.pack(fill="both", expand=True)
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        self.table = ttk.Treeview(table_frame, columns=_COLUMNS, show="headings", selectmode="none")
        for col, name, width in zip(_COLUMNS, _HEADINGS, _WIDTHS):
            self.table.heading(col, text=name)
            self.table.column(col, width=width)
        self.table.column("chosen", width=_WIDTHS[0], minwidth=_WIDTHS[0], stretch=False, anchor="center")
        self.table.bind("<Button-1>", self.click_selection)
        self.table.bind("<Double-1>", lambda event: "break")
        self.table.bind("<space>", self.keyboard_selection)
        self.table.bind("<Up>", lambda event: self.move_focus(-1))
        self.table.bind("<Down>", lambda event: self.move_focus(1))
        self.table.grid(row=0, column=0, sticky="nsew")

        vscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll = ttk.Scrollbar(table_frame, orient="horizontal", command=self.table.xview)
        hscroll.grid(row=1, column=0, sticky="ew")
        self.table.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)

        initial_status = (
            self._client_error
            if self._client_error
            else "Search your installed providers, then select up to five acceptable alternatives."
        )
        self.status = tk.StringVar(value=initial_status)
        ttk.Label(root, textvariable=self.status, wraplength=1050).pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def _set_busy(self, busy: bool) -> None:
        if busy:
            self.busy = True
            self._saved_button_states = [btn.instate(["disabled"]) for btn in self._action_buttons]
            for btn in self._action_buttons:
                btn.configure(state="disabled")
            self.cancel_button.configure(state="normal")
        else:
            self.busy = False
            for btn, was_disabled in zip(self._action_buttons, self._saved_button_states):
                if not was_disabled:
                    btn.configure(state="normal")
            self._saved_button_states = []
            self.cancel_button.configure(state="disabled")

    def cancel(self):
        if self.busy:
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status.set("Cancelling…")

    def quit(self):
        if self.busy:
            self.status.set("A bounded check is running. Cancel or close after it finishes.")
            return
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self.clear()
        self.worker.close()
        self.pool.shutdown()
        self.root.destroy()

    def clear(self):
        self.decision.set("")
        for row in self.sessions:
            proc = row.get("process")
            if proc is not None and proc.poll() is None:
                close(proc)
        self.sessions = []
        self.used = False
        self.metrics = None

    def check_network(self):
        if self.client is None:
            self.worker.close()
            raise ValueError(self._client_error or "Invalid qBittorrent port.")
        try:
            self.client.check_network()
        except Exception:
            self.worker.close()
            raise

    def run(self, label, task, finish, progress=None, on_error=None):
        self.cancel_event.clear()
        self._set_busy(True)
        self.status.set(label)
        job = self.pool.submit(task)

        def poll():
            self._after_id = None
            if progress:
                progress()
            if not job.done():
                self._after_id = self.root.after(120, poll)
                return
            self._set_busy(False)
            try:
                result = job.result()
            except Exception as exc:
                if on_error is not None:
                    on_error(exc)
                else:
                    self.status.set(str(exc))
                return
            try:
                finish(result)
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
            if "previous_observation" in row and "report" not in row and "error" not in row:
                previous = row["previous_observation"]
                age = observation_age(previous.get("checked_at"))
                transfer = f"Previous check {age} · {previous.get('transfer', 'No transfer observation')}"
                availability = f"Previous check · {previous.get('availability', 'Coverage unknown')}"
            elif row.get("status") and "report" in row:
                transfer = f"{transfer} · {row['status']}"
            size_num = provider_number(row, "fileSize")
            size_display = human_size(size_num) if size_num >= 0 else human_size(row.get("report", {}).get("size"))
            tracker = tracker_summary(row)
            self.table.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    "☐",
                    row.get("fileName", "Unknown"),
                    size_display,
                    seeds,
                    row.get("siteUrl", ""),
                    row.get("fileUrl", ""),
                    tracker,
                    transfer,
                    availability,
                ),
            )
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
            key = row.get("fileUrl", ""), row.get("fileName", ""), row.get("siteUrl", "")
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
            position = items.index(focused) + direction if focused in items else (0 if direction > 0 else len(items) - 1)
            item = items[max(0, min(position, len(items) - 1))]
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
        if self.client is None:
            self.status.set(self._client_error or "Invalid qBittorrent port.")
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
            message = f"{len(rows)} results shown. Select one to five acceptable alternatives."
            if getattr(self.client, "last_search_truncated", False):
                message += " (showing first 500 results)"
            if warnings:
                message += " Jackett needs configuration; its error row was excluded."
            self.status.set(message)

        def handle_login_error(exc):
            if isinstance(exc, InterruptedError):
                self.status.set("Search cancelled.")
            else:
                self.status.set(f"Local Web UI unavailable: {exc}")

        def handle_error(exc):
            if isinstance(exc, InterruptedError) or self.cancel_event.is_set():
                self.status.set("Search cancelled.")
                return
            if isinstance(exc, AuthError):
                dialog = _resolve("simpledialog")
                endpoint = f"http://127.0.0.1:{self.client.port}"
                title = f"Local qBittorrent Web UI ({endpoint})"
                user = dialog.askstring(title, f"Username for {endpoint}", parent=self.root)
                if user is None:
                    self.status.set("Sign-in cancelled.")
                    return
                password = dialog.askstring(title, f"Password for {endpoint}", show="*", parent=self.root)
                if password is None:
                    self.status.set("Sign-in cancelled.")
                    return

                def login_and_search():
                    if self.cancel_event.is_set():
                        raise InterruptedError("Search cancelled")
                    if self.client.call("auth/login", username=user, password=password).strip() not in (b"", b"Ok."):
                        raise ValueError("Login failed")
                    return self.client.search(query, cancel_event=self.cancel_event)

                self.run("Signing in and searching…", login_and_search, ready, on_error=handle_login_error)
                return
            self.status.set(f"Local Web UI unavailable: {exc}")

        def probe_and_search():
            if self.cancel_event.is_set():
                raise InterruptedError("Search cancelled")
            self.client.call("app/version")
            if self.cancel_event.is_set():
                raise InterruptedError("Search cancelled")
            return self.client.search(query, cancel_event=self.cancel_event)

        self.run("Searching installed providers…", probe_and_search, ready, on_error=handle_error)

    def compare(self):
        if self.busy:
            return
        selected = [
            {k: v for k, v in self.rows[int(i)].items() if k not in _STALE_COMPARE_KEYS}
            for i in self.table.selection()
        ]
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
            latest = None
            while True:
                try:
                    latest = updates.get_nowait()
                except queue.Empty:
                    break
            if latest is None:
                return
            rows, completed, total = latest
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
            if self.metrics.get("cancelled"):
                self.status.set("Comparison cancelled. Partial results shown.")
            else:
                self.status.set(
                    f"Comparison complete in {visible_ms / 1000:.1f}s. "
                    f"First results shown in {self.metrics['first_visible_ms'] / 1000:.1f}s. "
                    "Verify best match checks one piece."
                )

        compare_fn = _resolve("compare_candidates")
        self.run(
            "Preparing selected torrents…",
            lambda: compare_fn(
                selected,
                self.check_network,
                lambda *event: updates.put(event),
                worker=self.worker,
                cancel_event=self.cancel_event,
            ),
            ready,
            progress,
        )

    def verify(self):
        if self.busy or self.used or not self.sessions:
            return
        candidates = trial_candidates(self.sessions)
        if not candidates:
            self.status.set("Trial unavailable. None of the compared results has a known piece within 4 MiB.")
            return
        started = time.monotonic()
        updates = queue.Queue()
        total_trials = len(candidates)
        completed_trials = 0
        trial_started = threading.Event()
        verification_error = None
        verify_fn = _resolve("verify_best")

        def guarded_check_network():
            self.check_network()
            trial_started.set()

        def task():
            nonlocal verification_error
            try:
                verify_fn(
                    self.sessions,
                    guarded_check_network,
                    cancel_event=self.cancel_event,
                    on_progress=lambda row: updates.put(row),
                )
            except (subprocess.TimeoutExpired, TimeoutError, json.JSONDecodeError, ValueError, OSError, RuntimeError) as exc:
                if not trial_started.is_set():
                    raise
                verification_error = str(exc)

        def progress():
            nonlocal completed_trials
            drained = 0
            while True:
                try:
                    updates.get_nowait()
                    drained += 1
                except queue.Empty:
                    break
            if drained:
                completed_trials += drained
                self.render(sorted(self.sessions, key=rank, reverse=True) + [r for r in self.rows if "error" in r])
                self.status.set(f"Verified {completed_trials} of {total_trials} candidate(s)…")

        def ready(_):
            started_flag = trial_started.is_set()
            if started_flag:
                self.used = True
                now_iso = datetime.now(timezone.utc).isoformat()
                for row in self.sessions:
                    row["checked_at"] = now_iso
            self.decision.set(recommendation(self.sessions))
            self.render(sorted(self.sessions, key=rank, reverse=True) + [r for r in self.rows if "error" in r])
            if started_flag:
                self.update_shortlist()
            elapsed = round((time.monotonic() - started) * 1000)
            trials = [r["trial"] for r in self.sessions if "trial" in r]
            if self.metrics is not None and started_flag:
                self.metrics["verification_ms"] = elapsed
                self.metrics["inconclusive_trials"] = sum(t.get("Status") == "inconclusive" for t in trials)
                self.metrics["first_verified_ms"] = (
                    self.metrics.get("final_visible_ms", self.metrics["ranking_ms"]) + elapsed
                    if any(t.get("Status") == "piece verified" for t in trials)
                    else None
                )
            if verification_error:
                self.status.set(f"Verification ended early: {verification_error}")
            elif any(t.get("Status") == "trial cancelled" for t in trials):
                self.status.set("Verification cancelled.")
            elif not started_flag and self.cancel_event.is_set():
                self.status.set("Verification cancelled before any trial started.")
            else:
                self.status.set(f"Verification finished in {elapsed / 1000:.1f}s. Select the result you want to add.")

        self.run("Verifying one advertised piece…", task, ready, progress)

    def add(self):
        selection = self.table.selection()
        if self.busy or len(selection) != 1:
            if not self.busy:
                self.status.set("Check exactly one result to add. Use Clear selection to start again.")
            return
        if self.client is None:
            self.status.set(self._client_error or "Invalid qBittorrent port.")
            return
        row = self.rows[int(selection[0])]
        try:
            validate_safe_url(row.get("fileUrl", ""), ("https", "magnet"))
        except ValueError:
            self.status.set("Unsupported download link.")
            return

        def ready(result):
            message = add_message(result)
            if self.shortlist is not None and message != "qBittorrent declined the result.":
                chosen = {
                    "fileName": row.get("fileName", ""),
                    "fileUrl": row.get("fileUrl", ""),
                    "hash": row.get("report", {}).get("hash"),
                    "added_at": datetime.now(timezone.utc).isoformat(),
                }
                if not self.update_shortlist(chosen=chosen):
                    return
            self.status.set(message)

        add_fn = _resolve("add_result")
        self.run("Adding selected result…", lambda: add_fn(self.client, row, stopped="true"), ready)

    def save_shortlist(self):
        if self.busy:
            return
        selected = [self.rows[int(i)] for i in self.table.selection()]
        rows = selected if len(selected) >= 2 else self.rows if self.shortlist else selected
        if not 2 <= len(rows) <= 5:
            self.status.set("Check two to five acceptable releases to save a shortlist.")
            return
        destination = _resolve("filedialog").asksaveasfilename(
            parent=self.root,
            title="Save shortlist",
            defaultextension=".json",
            initialfile="torrent-shortlist.json",
            filetypes=[("Shortlist", "*.json")],
        )
        if not destination:
            return
        case = comparison_input(rows, self.query.get())
        case.update(shortlist_version=1, chosen=self.shortlist.get("chosen") if self.shortlist else None)
        for row, observation in zip(rows, case["observations"]):
            if "checked_at" in row:
                transfer, availability = evidence(row)
                observation.update(checked_at=row["checked_at"], transfer=transfer, availability=availability)
            elif "previous_observation" in row:
                observation.update(row["previous_observation"])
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
        self.shortlist_status.set("Chosen · " + chosen.get("fileName", "") if chosen else "No release chosen yet")

    def open_shortlist(self):
        if self.busy:
            return
        path = _resolve("filedialog").askopenfilename(
            parent=self.root,
            title="Open shortlist",
            filetypes=[("Shortlist", "*.json")],
        )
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
        rows = [
            dict(candidate, previous_observation=observation)
            for candidate, observation in zip(self.shortlist["candidates"], self.shortlist["observations"])
        ]
        self.render(rows)
        self.choices = set(self.row_choices)
        self.refresh_selection()
        self.compare()

    def update_shortlist(self, chosen=_UNSET):
        if self.shortlist is None:
            return False
        updated = dict(self.shortlist, observations=[dict(obs) for obs in self.shortlist["observations"]])
        if chosen is not _UNSET:
            updated["chosen"] = chosen
        for row in self.rows:
            if "checked_at" not in row:
                continue
            transfer, availability = evidence(row)
            links = [row.get("fileUrl", "")] + [source.get("fileUrl", "") for source in row.get("sources", [])]
            for index, candidate in enumerate(updated["candidates"]):
                if candidate["fileUrl"] in links:
                    observation = {
                        key: row[key]
                        for key in ("report", "trial", "error", "sources", "checked_at")
                        if key in row
                    }
                    observation.update(transfer=transfer, availability=availability)
                    updated["observations"][index] = observation
        try:
            write_shortlist(self.shortlist_path, updated)
        except OSError as exc:
            self.shortlist_status.set(f"Shortlist could not be saved · {exc}")
            self.status.set(f"Could not update shortlist · {exc}")
            return False
        self.shortlist = updated
        self.show_shortlist()
        return True

    def save_comparison(self):
        if self.busy:
            return
        selected = self.table.selection()
        rows = [self.rows[int(i)] for i in selected] if selected else self.rows if self.sessions else []
        try:
            case = comparison_input(rows, self.query.get())
            destination = _resolve("filedialog").asksaveasfilename(
                parent=self.root,
                title="Save comparison",
                defaultextension=".json",
                initialfile="torrent-comparison.json",
                filetypes=[("Comparison data", "*.json")],
            )
            if destination:
                paths.write_atomic(
                    Path(destination),
                    (json.dumps(case, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
                )
                self.status.set("Comparison saved with original links, seed estimates and observations.")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def inspect_files(self):
        if self.busy:
            self.status.set("A bounded check is running. Inspect files after it finishes.")
            return
        selected = self.table.selection()
        if len(selected) != 1:
            self.status.set("Select one result to inspect its files.")
            return
        try:
            details = _format_metadata_details(self.rows[int(selected[0])])
        except ValueError as exc:
            self.status.set(str(exc))
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Torrent files")
        dialog.transient(self.root)
        dialog.geometry("680x420")
        frame = ttk.Frame(dialog, padding=8)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        text = tk.Text(frame, wrap="word")
        text.insert("1.0", details)
        text.configure(state="disabled")
        text.grid(row=0, column=0, sticky="nsew")
        vscroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        vscroll.grid(row=0, column=1, sticky="ns")
        text.configure(yscrollcommand=vscroll.set)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(pady=(0, 8))
