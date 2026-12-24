"""Local qBittorrent search and one-piece comparison launcher and compatibility re-exports."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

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
from thc.ui import Window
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


def main() -> None:
    root = tk.Tk()
    Window(root)
    root.mainloop()


if __name__ == "__main__":
    main()
