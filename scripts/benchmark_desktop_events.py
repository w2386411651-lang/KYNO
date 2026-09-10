"""Offline Tk responsiveness probe using synthetic progress and ranking data only."""

from __future__ import annotations

import argparse
import json
import queue
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, cast


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source.resolve()))
    from il18_screen.af3_remote import Af3RemoteJob
    from il18_screen.esmfold2_panel import EsmFold2Panel
    from il18_screen.gui import BatchApp
    from il18_screen.ranked_results import RankedResultsReview

    results: dict[str, Any] = {"fixture": "synthetic_only", "network_calls": 0}
    for engine, cls in (("main", BatchApp), ("esmfold2", EsmFold2Panel)):
        root = tk.Tk()
        root.withdraw()
        app = cast(Any, object.__new__(cls))
        app._destroyed = False
        app.events = queue.Queue()
        app.personal_update_progress = tk.DoubleVar(root)
        app.personal_update_status = tk.StringVar(root)
        app.transfer_status = tk.StringVar(root)
        app.after = root.after
        app.after_cancel = root.after_cancel
        count = 50_000
        for index in range(count):
            app.events.put(
                ("personal_update_progress", (index, count, 1.0)) if engine == "main" else
                ("transfer", (index, count))
            )
        heartbeat_times: list[float] = []
        started = time.perf_counter()

        def heartbeat(
            app: Any = app,
            root: tk.Tk = root,
            heartbeat_times: list[float] = heartbeat_times,
            started: float = started,
        ) -> None:
            heartbeat_times.append(time.perf_counter() - started)
            if app.events.empty():
                root.quit()
            else:
                root.after(2, heartbeat)

        root.after(0, heartbeat)
        root.after(15_000, root.quit)
        app._drain_events()
        first_turn = time.perf_counter() - started
        remaining = app.events.qsize()
        root.mainloop()
        intervals = [heartbeat_times[0]] + [
            right - left for left, right in zip(heartbeat_times, heartbeat_times[1:], strict=False)
        ]
        results[engine] = {
            "messages": count,
            "first_turn_ms": round(first_turn * 1000, 3),
            "messages_left_after_first_turn": remaining,
            "heartbeat_count": len(heartbeat_times),
            "max_heartbeat_gap_ms": round(max(intervals) * 1000, 3),
            "drained": app.events.empty(),
        }
        app._destroyed = True
        root.destroy()

    root = tk.Tk()
    root.withdraw()
    app = cast(Any, object.__new__(BatchApp))
    app.af3_server_main_page = ttk.Frame(root)
    app.af3_server_details_page = ttk.Frame(root)
    app.af3_server_detail_page_size = 100
    app._af3_detail_search_binding_added = True
    app._af3_detail_download_busy = False
    rows = [{"candidate_name": f"fixture_{i:05d}", "pair_iptm_min": (i % 100) / 100}
            for i in range(10_000)]
    review = RankedResultsReview(rows)
    before = time.perf_counter()
    review.prepare()
    prepare_ms = (time.perf_counter() - before) * 1000
    before = time.perf_counter()
    app._show_af3_server_summary(
        Af3RemoteJob(
            job_id="synthetic_fixture", status="completed", remote_job_dir="/fixture"
        ),
        {"candidates": rows}, prepared_review=review,
    )
    results["af3_details"] = {
        "synthetic_candidates": len(rows),
        "visible_rows": len(app.af3_server_detail_rows),
        "prepare_ms": round(prepare_ms, 3),
        "build_page_ms": round((time.perf_counter() - before) * 1000, 3),
    }
    root.destroy()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
