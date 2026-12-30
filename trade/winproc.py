"""Helpers to spawn child processes without flashing a console window on Windows."""

from __future__ import annotations

import os
import subprocess


def hidden_kwargs(*, nt: bool | None = None) -> dict:
    """Keyword arguments for subprocess.run / Popen that hide any console window on Windows."""
    is_nt = (os.name == "nt") if nt is None else bool(nt)
    if not is_nt:
        return {}
    out: dict = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    if hasattr(subprocess, "STARTUPINFO"):
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        out["startupinfo"] = si
    return out
