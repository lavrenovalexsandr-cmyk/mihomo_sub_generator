#!/usr/bin/env bash
set -Eeuo pipefail

# Bootstrap installer for the in-progress VPS installer.
# This branch pin is intentional for disposable testing. Switch to a release
# tag (or main after the PR is merged) before publishing the stable command.
REPOSITORY="lavrenovalexsandr-cmyk/mihomo_sub_generator"
INSTALL_REF="feature/vps-installer"
INSTALL_REF_API="${INSTALL_REF//\//%2F}"
COMMIT_API_URL="https://api.github.com/repos/${REPOSITORY}/commits?sha=${INSTALL_REF_API}&per_page=1"

if [[ "${EUID}" -ne 0 ]]; then
    echo "Run this installer as root." >&2
    echo "Log in as root (or switch to a root shell) and rerun the command." >&2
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

echo "Resolving Mihomo Subscription Generator (${INSTALL_REF})..."
curl --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 60 \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    -H "User-Agent: mihomo-sub-generator-installer" \
    "${COMMIT_API_URL}" --output "${COMMIT_METADATA}"

INSTALL_COMMIT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[0]["sha"])' "${COMMIT_METADATA}")"
if [[ ! "${INSTALL_COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
    echo "GitHub returned an invalid commit SHA." >&2
    exit 1
fi

ARCHIVE_URL="https://codeload.github.com/${REPOSITORY}/tar.gz/${INSTALL_COMMIT}"
echo "Downloading Mihomo Subscription Generator (${INSTALL_REF} @ ${INSTALL_COMMIT})..."
curl --fail --location --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 300 \
    "${ARCHIVE_URL}" --output "${ARCHIVE}"

tar -tzf "${ARCHIVE}" >/dev/null
tar -xzf "${ARCHIVE}" --strip-components=1 -C "${SOURCE_DIR}"

for required in app/main.py requirements.txt templates/by_Lavrenov.yaml scripts/installer/core.py; do
    if [[ ! -f "${SOURCE_DIR}/${required}" ]]; then
        echo "Downloaded source archive is incomplete (missing ${required})." >&2
        exit 1
    fi
done

cd "${SOURCE_DIR}"
echo "Starting the interactive installer..."
python3 -m scripts.installer.core --apply --source-dir "${SOURCE_DIR}"
