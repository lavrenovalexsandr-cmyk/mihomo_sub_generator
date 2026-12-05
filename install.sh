#!/usr/bin/env bash
set -Eeuo pipefail

# Download a pinned source snapshot and start the interactive VPS installer.
REPOSITORY="lavrenovalexsandr-cmyk/mihomo_sub_generator"
INSTALL_REF="${INSTALL_REF:-main}"

if [[ ! "${INSTALL_REF}" =~ ^[A-Za-z0-9._/-]+$ || "${INSTALL_REF}" == -* ]]; then
    echo "Invalid INSTALL_REF. Use a branch, tag, or commit-like ref." >&2
    exit 2
fi

if [[ "${EUID}" -ne 0 ]]; then
    echo "Run this installer as root." >&2
    echo "Example: curl -fsSL https://raw.githubusercontent.com/${REPOSITORY}/${INSTALL_REF}/install.sh | sudo bash" >&2
    exit 2
fi

for command in curl tar python3 mktemp; do
    if ! command -v "${command}" >/dev/null 2>&1; then
        echo "Required command is missing: ${command}" >&2
        exit 2
    fi
done

python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required.")
PY

umask 077
WORK_DIR="$(mktemp -d /tmp/mihomo-sub-generator-installer.XXXXXX)"
trap 'rm -rf -- "${WORK_DIR}"' EXIT

ARCHIVE="${WORK_DIR}/source.tar.gz"
COMMIT_METADATA="${WORK_DIR}/commit.json"
SOURCE_DIR="${WORK_DIR}/source"
mkdir -m 700 "${SOURCE_DIR}"

INSTALL_REF_API="${INSTALL_REF//\//%2F}"
# Avoid stale intermediary caches when a branch has just received a fix.
CACHE_BUSTER="$(date +%s)"
COMMIT_API_URL="https://api.github.com/repos/${REPOSITORY}/commits?sha=${INSTALL_REF_API}&per_page=1&cache_bust=${CACHE_BUSTER}"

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

ARCHIVE_URL="https://codeload.github.com/${REPOSITORY}/tar.gz/${INSTALL_COMMIT}"
echo "Downloading source (${INSTALL_REF} @ ${INSTALL_COMMIT})..."
curl --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 300 \
    "${ARCHIVE_URL}" --output "${ARCHIVE}"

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

cd "${SOURCE_DIR}"
# The bootstrap is piped to bash, so its original stdin contains the script.
# Replace stdin with the controlling terminal before starting the interactive installer.
if [[ ! -r /dev/tty ]]; then
    echo "An interactive terminal is required to run the installer." >&2
    echo "Run this command from an interactive SSH or local terminal." >&2
    exit 2
fi
exec </dev/tty

echo "Starting the interactive installer..."
python3 -m scripts.installer.core --apply --source-dir "${SOURCE_DIR}"
