#!/usr/bin/env python3
"""Shared subprocess execution helpers for installer system commands."""
from __future__ import annotations

import subprocess
from pathlib import Path


APT_GET = "/usr/bin/apt-get"
APT_LOCK_TIMEOUT_SECONDS = 600


def run_command(
    command: list[str],
    *,
    timeout: int = 300,
    capture_output: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command, making every APT operation wait for dpkg's lock.

    Debian and Ubuntu may run unattended-upgrades immediately after boot or
    provisioning. Apply the same bounded lock wait to every apt-get command,
    regardless of which installer stage or access mode invokes it.
    """
    command = list(command)
    if command and Path(command[0]).name == "apt-get":
        print(
            "Checking APT/dpkg availability (lock wait limit: "
            f"{APT_LOCK_TIMEOUT_SECONDS // 60} minutes)..."
        )
        command = [
            command[0],
            "-o",
            f"DPkg::Lock::Timeout={APT_LOCK_TIMEOUT_SECONDS}",
            *command[1:],
        ]
    return subprocess.run(
        command,
        check=True,
        text=True,
        capture_output=capture_output,
        timeout=timeout,
    )
