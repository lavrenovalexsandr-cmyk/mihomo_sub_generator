# Mihomo Subscription Generator

Self-hosted web application for generating personalized Mihomo YAML files from a fixed user template and read-only data from a 3x-ui panel.

## Core principle

The YAML template is the source of truth. The generator does not parse, rebuild, normalize, optimize, merge, or otherwise restructure YAML. It replaces only an explicit whitelist of markers; all other template content must remain byte-for-byte unchanged.

Template: `templates/by_Lavrenov.yaml`.

### Allowed markers

| Marker | Value source |
| --- | --- |
| `__CLIENT_SUBSCRIPTION_URL__` | Selected client's personal Clash/Mihomo subscription URL, assembled from 3x-ui subscription settings and `subId` |
| `__SUBSCRIPTION_UPDATE_INTERVAL__` | User-selected value in the web interface |
| `__DERIVED_PROVIDER_NAME__` | Deterministic value derived from the full subscription URL |

The provider name uses the lowercase hostname with dots replaced by hyphens, plus a short stable hash of the full personal Clash/Mihomo URL. Same URL -> same name; different URLs on the same host -> different names.

Unknown or unresolved markers cause generation to fail.

## MVP workflow

1. Configure the 3x-ui panel URL, API path, and API token.
2. Send the token in the `Authorization: Bearer <token>` header and read clients and subscription settings.
3. Select an enabled client with a `subId`.
4. Select one of the local YAML templates from the `templates/` directory.
5. Set the update interval in seconds.
6. Replace exactly the three allowed markers in the selected template.
7. Download the generated YAML or copy the selected client's ordinary 3x-ui subscription URL (the standard subscription format).

The app never calls 3x-ui mutation endpoints. The `POST /panel/api/setting/all` endpoint is used only to read settings; the panel exposes that read operation as POST.

## Technology

- Python + FastAPI
- Server-rendered HTML; no separate frontend framework
- SQLite for application settings
- HTTPX for 3x-ui requests
- Fernet encryption for the stored 3x-ui API token

## Security

- Protect the administrative interface with a dedicated login page, signed HttpOnly session cookies, and per-form CSRF tokens.
- Session cookies use SameSite=Lax and expire after 12 hours. Set `APP_COOKIE_SECURE=true` when serving the app over HTTPS.
- Encrypt the stored 3x-ui API token using `APP_ENCRYPTION_KEY`.
- `APP_ADMIN_USERNAME` and `APP_ADMIN_PASSWORD` protect the web interface only; they are not 3x-ui credentials.
- Keep the database and generated files outside the public/static directory, with restrictive permissions.
- Never log credentials, subscription IDs, full subscription URLs, or generated YAML contents.
- Use HTTPS at the public reverse-proxy boundary when deployed.
- Do not publish partial output if a marker is missing or unknown.

## Explicitly out of scope

- Creating or modifying proxy entries.
- Parsing client protocol settings or constructing Mihomo proxies.
- Parsing or restructuring YAML.
- Editing routing, DNS, TUN, Sniffer, proxy groups, rule-providers, rules, or their order.
- Automatic changes to 3x-ui panel settings or proxy entries.
- Uploading/managing templates through the web interface or downloading templates from arbitrary URLs. The UI can select existing local YAML files from `templates/`.
- Any 3x-ui mutation operation.

## Local development

Python 3.11 or newer is recommended.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
```

Generate an encryption key and put it in `.env`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set unique values for `APP_ADMIN_PASSWORD`, `APP_CSRF_SECRET`, and `APP_ENCRYPTION_KEY` in `.env`, then load the environment and start:

```bash
set -a
. ./.env
set +a
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`. The application presents its own login page; use `APP_ADMIN_USERNAME` and `APP_ADMIN_PASSWORD`.

Run the full test suite from a clean checkout with:

```bash
python3 scripts/run_tests.py -q
```

The helper creates or reuses the repository-local `.venv`, installs both application and development dependencies from `requirements.txt` and `requirements-dev.txt`, then runs pytest inside that environment. It never installs pytest into system Python and never uses `sudo pip`. To recreate the isolated environment from scratch, pass `--recreate` before pytest arguments:

```bash
python3 scripts/run_tests.py --recreate -q
```

On minimal Ubuntu/Debian installations where venv support is missing, the helper prints the required `python3-venv` APT command.

Back up the encryption key securely. If it is lost, the stored 3x-ui API token cannot be decrypted.

## VPS deployment

The VPS installer is under development. The initial supported targets are Ubuntu Server 24.04 LTS and Debian 12 (Bookworm), amd64/arm64. The initial installer supports public IPv4 or DNS-domain access. IP mode requires a demonstrably fresh Nginx topology. Domain mode adds a dedicated vhost only when the hostname does not conflict with an existing exact or wildcard Nginx vhost; unrelated sites are left intact. IP-mode HTTPS uses a short-lived certificate and the IPv4 default TLS server, so see [`docs/INSTALLER.md`](docs/INSTALLER.md) before deployment.

The installer currently uses Let's Encrypt staging certificates only (untrusted test certificates); production certificate issuance is deliberately disabled. It will preserve existing 3x-ui/Nginx configuration, use backups and rollback, and will not open the application's internal port in the firewall. It will not install Caddy or Docker. It will not modify the production VPS as part of development.

Read the full [VPS installer architecture and deployment requirements](docs/INSTALLER.md).

### Install directly from GitHub

On a supported VPS, the bootstrap installer can be started without installing Git or cloning the repository:

```bash
curl -fsSL https://raw.githubusercontent.com/lavrenovalexsandr-cmyk/mihomo_sub_generator/main/install.sh | sudo bash
```

The bootstrap requires root, curl, tar, and Python 3.11 or newer. It resolves the selected ref to an exact Git commit, downloads that source archive into a private temporary directory, validates the archive and required files, then opens the existing interactive Install/Remove flow. The temporary source is removed when the installer exits. The bootstrap does not bypass the installer's OS, architecture, or host preflight checks.

Run the current read-only preflight checks on a supported VPS with:

```bash
sudo python3 scripts/installer/preflight.py --check
```

Optionally validate a planned public UI address before installation:

```bash
sudo python3 scripts/installer/preflight.py --check --domain panel.example.com
# or
sudo python3 scripts/installer/preflight.py --check --ip 203.0.113.10
```

This read-only preflight checks the supported OS/release and architecture, Python, APT, systemd, Nginx configuration and service state, a summary of the active Nginx topology, TCP listeners on ports 80/443, free disk space, and an optional domain/IP. Domain validation checks syntax and DNS resolution; the ACME HTTP-01 request is the final external reachability check. It does not install packages or change files, services, firewall rules, or Nginx configuration. Nginx absence and other deployment-specific conditions are reported as warnings where installation may still be possible after explicit confirmation. The core installer currently provides an interactive Install/Remove menu. Removal is intentionally complete: it deletes the generator, its mutable data and configuration, its locally stored Let's Encrypt certificates, and only its own Nginx/systemd files. It does not uninstall Nginx or alter unrelated sites or firewall rules.


### Core installer (development stage)

From a checkout of this branch, inspect the read-only deployment plan:

```bash
python3 -m scripts.installer.core
```

To explicitly start the initial host deployment:

```bash
sudo python3 -m scripts.installer.core --apply
```

The apply flow first offers **Install** or **Remove**. Install then prompts securely for admin credentials and the public UI host (IPv4 or DNS domain). Remove requires typing `REMOVE` and deletes the complete generator installation, including its database, generated files, configuration, local certificates and managed Nginx files; it preserves the Nginx package, unrelated sites and firewall rules. It refreshes APT indexes, installs `python3-venv`, and creates the dedicated service account, app files, Python venv, protected configuration/state, random loopback port and UI path, and systemd service. It configures HTTPS with Nginx and Let's Encrypt for the selected access mode, but does not touch the firewall or modify 3x-ui. Re-running initial installation is refused; updates will have a separate state-preserving workflow. See [docs/INSTALLER.md](docs/INSTALLER.md) before using it on a VPS.

## Development

Develop and test locally or in an isolated environment first. Do not install on the production VPS, change its reverse proxy, or route production traffic until local tests pass and deployment is explicitly approved.
