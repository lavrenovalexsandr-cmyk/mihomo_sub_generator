#!/usr/bin/env python3
"""Shared subprocess execution helpers for installer system commands."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .settings import APT_GET


APT_LOCK_TIMEOUT_SECONDS = 600


def run_command(
    command: list[str],
    *,
    timeout: int = 300,
    capture_output: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command, making every APT operation wait for dpkg's lock.

    APT output is always streamed to the terminal, even when the caller
    normally captures output. This keeps lock waits, downloads and dpkg
    progress visible during installer stages that wrap command errors.
    """
    command = list(command)
    is_apt = bool(command and Path(command[0]).name == "apt-get")
    if is_apt:
        operation = " ".join(command[1:])
        print(
            f"APT: starting 'apt-get {operation}' "
            f"(dpkg lock wait limit: {APT_LOCK_TIMEOUT_SECONDS // 60} minutes)",
            flush=True,
        )
        command = [
            command[0],
            "-o",
            f"DPkg::Lock::Timeout={APT_LOCK_TIMEOUT_SECONDS}",
            *command[1:],
        ]
        # Do not hide apt-get's own diagnostics behind run_checked()'s
        # capture_output=True. In particular, apt prints which process owns
        # a lock while it waits for that lock to become available.
        capture_output = False

    result = subprocess.run(
        command,
        check=True,
        text=True,
        capture_output=capture_output,
        timeout=timeout,
    )
    if is_apt:
        print(f"APT: finished 'apt-get {' '.join(command[3:])}' successfully.", flush=True)
    return result
