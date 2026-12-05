#!/usr/bin/env python3
"""Create an isolated development environment and run the complete test suite.

This helper never installs OS packages or changes the system Python. If the
venv module is unavailable on a minimal Ubuntu/Debian host, it prints the
exact distro package needed and exits.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import venv
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VENV_DIR = ROOT / ".venv"
PYTHON = VENV_DIR / "bin" / "python"
REQUIREMENTS = ROOT / "requirements.txt"
DEV_REQUIREMENTS = ROOT / "requirements-dev.txt"


def run(command: list[str], *, cwd: Path = ROOT) -> None:
    subprocess.run(command, cwd=cwd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap an isolated Python environment and run pytest"
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="remove and recreate the repository .venv (does not affect system Python)",
    )
    args, pytest_args = parser.parse_known_args()

    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required to run the test suite.", file=sys.stderr)
        return 2

    for required in (REQUIREMENTS, DEV_REQUIREMENTS):
        if not required.is_file():
            print(f"Required file is missing: {required}", file=sys.stderr)
            return 2

    if VENV_DIR.is_symlink():
        print(f"Refusing to use a symlink as the test environment: {VENV_DIR}", file=sys.stderr)
        return 2
    if args.recreate and VENV_DIR.exists():
        shutil.rmtree(VENV_DIR)

    if not PYTHON.is_file():
        try:
            venv.EnvBuilder(with_pip=True).create(VENV_DIR)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Could not create the test virtual environment: {exc}", file=sys.stderr)
            print(
                "On Ubuntu 24.04 / Debian 12 install the venv support package, "
                "then rerun this command:\\n"
                "  sudo apt-get update && sudo apt-get install -y python3-venv",
                file=sys.stderr,
            )
            return 2

    print("Installing application and test dependencies into .venv (system Python is unchanged)...")
    try:
        run([
            str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check",
            "-r", str(REQUIREMENTS), "-r", str(DEV_REQUIREMENTS),
        ])
        run([str(PYTHON), "-m", "pytest", *pytest_args])
    except subprocess.CalledProcessError as exc:
        return exc.returncode or 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
