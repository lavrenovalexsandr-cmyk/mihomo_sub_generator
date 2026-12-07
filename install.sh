#!/usr/bin/env bash
set -Eeuo pipefail

# Download a pinned source snapshot and start the interactive VPS installer.
REPOSITORY="lavrenovalexsandr-cmyk/mihomo_sub_generator"
INSTALL_REF="${INSTALL_REF:-main}"
CURRENT_STAGE="bootstrap initialization"

log_stage() {
    CURRENT_STAGE="$1"
    printf '[BOOTSTRAP] %s | %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$CURRENT_STAGE"
}

on_exit() {
    local status=$?
    if [[ "$status" -eq 0 ]]; then
        log_stage "Bootstrap finished successfully"
    else
        printf '[BOOTSTRAP][FAILED] %s | exit code: %s\n' "$CURRENT_STAGE" "$status" >&2
    fi
    rm -rf -- "${WORK_DIR:-}"
}

if [[ ! "${INSTALL_REF}" =~ ^[A-Za-z0-9._/-]+$ || "${INSTALL_REF}" == -* ]]; then
    echo "Invalid INSTALL_REF. Use a branch, tag, or commit-like ref." >&2
    exit 2
fi

if [[ "${EUID}" -ne 0 ]]; then
    echo "Run this installer as root." >&2
    echo "Example: curl -fsSL https://raw.githubusercontent.com/${REPOSITORY}/${INSTALL_REF}/install.sh | sudo bash" >&2
    exit 2
fi

log_stage "Check required system commands"
for command in curl tar python3 mktemp; do
    if ! command -v "${command}" >/dev/null 2>&1; then
        echo "Required command is missing: ${command}" >&2
        exit 2
    fi
done

log_stage "Check Python version"
python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required.")
PY

umask 077
WORK_DIR="$(mktemp -d /tmp/mihomo-sub-generator-installer.XXXXXX)"
trap on_exit EXIT

ARCHIVE="${WORK_DIR}/source.tar.gz"
COMMIT_METADATA="${WORK_DIR}/commit.json"
SOURCE_DIR="${WORK_DIR}/source"
mkdir -m 700 "${SOURCE_DIR}"

log_stage "Prepare temporary workspace"
INSTALL_REF_API="${INSTALL_REF//\//%2F}"
# Avoid stale intermediary caches when a branch has just received a fix.
CACHE_BUSTER="$(date +%s)"
COMMIT_API_URL="https://api.github.com/repos/${REPOSITORY}/commits?sha=${INSTALL_REF_API}&per_page=1&cache_bust=${CACHE_BUSTER}"

log_stage "Resolve branch/tag to an exact commit"
echo "Resolving Mihomo Subscription Generator (${INSTALL_REF})..."
curl --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -H "User-Agent: mihomo-sub-generator-installer" \
    "${COMMIT_API_URL}" --output "${COMMIT_METADATA}"

INSTALL_COMMIT="$(python3 -c 'import json,sys; data=json.load(open(sys.argv[1], encoding="utf-8")); print(data[0]["sha"] if isinstance(data, list) and data else "")' "${COMMIT_METADATA}")"
if [[ ! "${INSTALL_COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "GitHub did not return a valid commit SHA for ${INSTALL_REF}." >&2
    exit 1
fi

log_stage "Download source archive"
ARCHIVE_URL="https://codeload.github.com/${REPOSITORY}/tar.gz/${INSTALL_COMMIT}"
echo "Downloading source (${INSTALL_REF} @ ${INSTALL_COMMIT})..."
curl --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 300 \
    "${ARCHIVE_URL}" --output "${ARCHIVE}"

log_stage "Validate archive paths and extract source"
# Reject malformed archives and path traversal before extracting the snapshot.
tar -tzf "${ARCHIVE}" | python3 -c '
import pathlib, sys
for raw in sys.stdin:
    name = raw.rstrip("\n")
    path = pathlib.PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise SystemExit("Unsafe path in downloaded source archive")
'
tar -xzf "${ARCHIVE}" --strip-components=1 --no-same-owner --no-same-permissions -C "${SOURCE_DIR}"

log_stage "Validate required source files"
for required in \
    app/main.py \
    requirements.txt \
    templates/by_Lavrenov.yaml \
    scripts/installer/__init__.py \
    scripts/installer/core.py \
    scripts/installer/preflight.py; do
    if [[ ! -f "${SOURCE_DIR}/${required}" ]]; then
        echo "Downloaded source archive is incomplete (missing ${required})." >&2
        exit 1
    fi
done

log_stage "Prepare interactive terminal"
cd "${SOURCE_DIR}"
# The bootstrap is piped to bash, so the shell's original stdin is not
# available for prompts. Redirect the Python process directly from the TTY.
if [[ ! -r /dev/tty ]]; then
    echo "An interactive terminal is required to run the installer." >&2
    echo "Run this command from an interactive SSH or local terminal." >&2
    exit 2
fi

log_stage "Launch Python installation manager"
echo "Starting the interactive installer..."
python3 -m scripts.installer.core --apply --source-dir "${SOURCE_DIR}" </dev/tty
