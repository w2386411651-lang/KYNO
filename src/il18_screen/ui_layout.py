"""Shared sizing rules for KYNO desktop windows."""

from __future__ import annotations

import tkinter as tk

_SCREEN_EDGE_ALLOWANCE = 40


def bounded_window_geometry(
    desired_width: int,
    desired_height: int,
    *,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int]:
    """Fit a requested window inside the visible screen with a taskbar allowance."""

    available_width = max(320, int(screen_width) - _SCREEN_EDGE_ALLOWANCE)
    available_height = max(240, int(screen_height) - _SCREEN_EDGE_ALLOWANCE)
    return (
        min(max(1, int(desired_width)), available_width),
        min(max(1, int(desired_height)), available_height),
    )


def fit_window_to_screen(
    window: tk.Tk | tk.Toplevel,
    *,
    desired_width: int,
    desired_height: int,
    minimum_width: int,
    minimum_height: int,
) -> tuple[int, int]:
    """Apply a bounded, centered geometry and a reachable minimum size."""

    screen_width = int(window.winfo_screenwidth())
    screen_height = int(window.winfo_screenheight())
    width, height = bounded_window_geometry(
        desired_width,
        desired_height,
        screen_width=screen_width,
        screen_height=screen_height,
    )
    window.minsize(min(int(minimum_width), width), min(int(minimum_height), height))
    left = max(0, (screen_width - width) // 2)
    top = max(0, (screen_height - height - _SCREEN_EDGE_ALLOWANCE) // 2)
    window.geometry(f"{width}x{height}+{left}+{top}")
    return width, height
