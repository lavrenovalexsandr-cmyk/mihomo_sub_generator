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
# For a local deployment under a URL prefix, append:
# --root-path "$APP_BASE_PATH"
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

For disposable testing of the current installer branch, use a root shell and run:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/lavrenovalexsandr-cmyk/mihomo_sub_generator/feature/vps-installer/install.sh)
```

This downloads a temporary source archive; Git is not required. The branch URL is temporary and will be replaced by a stable release URL after testing.

The universal VPS installer and management CLI are under development. The initial supported targets are Ubuntu Server 24.04 LTS and Debian 12 (Bookworm) and Debian 13 (Trixie), amd64/arm64. For automatic public access, the installer creates its own dedicated Nginx HTTPS virtual host. TLS setup offers to obtain/reuse a Let's Encrypt certificate with automatic renewal or use an existing one. Certbot is installed only after consent. DNS and IP certificates use HTTP-01; IP certificates require Certbot 5.4.0 or newer. Public inbound TCP 80 is required for issuance and renewal; the installer does not change firewall rules. Existing Nginx sites are not edited. If Nginx is missing, automatic mode offers to install and start it after explicit consent. Skip mode leaves the application on loopback. See [`docs/INSTALLER.md`](docs/INSTALLER.md) before deployment.

The installer will preserve existing 3x-ui/Nginx configuration, create and manage only its own dedicated Nginx virtual-host file, use backups and rollback, and will not open the application's internal port in the firewall. It will not install Caddy or Docker. It will not modify the production VPS as part of development.

Read the full [VPS installer architecture and deployment requirements](docs/INSTALLER.md).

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

This read-only preflight checks the supported OS/release and architecture, Python, APT, systemd, Nginx configuration and service state, a summary of the active Nginx topology, TCP listeners on ports 80/443, Certbot presence/version, free disk space, and an optional domain/IP. Domain validation checks syntax and DNS resolution. The preflight does not install packages or change files, services, firewall rules, or Nginx configuration. Missing or unsupported Nginx integration is reported as a warning because the application can still be installed in loopback-only mode. The full management CLI is not yet available.


### Core installer (development stage)

From a checkout of this branch, inspect the read-only deployment plan:

```bash
python3 -m scripts.installer.core
```

To explicitly start the initial host deployment:

```bash
sudo python3 -m scripts.installer.core --apply
```

The apply flow prompts securely for admin credentials and the public UI host (IPv4 or DNS domain). It refreshes APT indexes, installs `python3-venv`, and creates the dedicated service account, app files, Python venv, protected configuration/state, random loopback port and UI path, and systemd service. It then offers automatic web setup, skip, or cancel. Automatic mode asks whether to obtain/reuse a Let's Encrypt certificate with automatic renewal or use an existing one. Certbot is installed only after consent; DNS names and IPv4 addresses use HTTP-01 validation, with Certbot 5.4.0+ required for IP certificates. The existing-certificate option asks for full-chain and private-key paths. It then creates a standalone installer-owned HTTPS virtual host in its own Nginx file; it never edits another server block. If Nginx is missing, automatic mode first asks permission to install and start the Nginx package. If certificate validation or configuration fails, the application can remain loopback-only or the installation can be cancelled. Neither path changes firewall rules. Skip is a successful loopback-only installation. At startup the installer offers Install, Remove, Reinstall, or Exit before changing the VPS. Remove opens a second menu for full removal or removal while preserving data. Reinstall offers two modes: preserve data (keep database, generated files, credentials, secrets and local templates) or clean reinstall (reset them and create new credentials/secrets, with a typed `CLEAN` confirmation). Both modes rebuild the code and virtual environment, generate a new loopback port and secret UI path, and let the administrator keep or change the saved IP/domain target independently of the data-reset choice. A standalone installer-managed Nginx virtual-host file is updated for the newly generated port/path even when the target is kept. When changing the target, TLS setup offers to obtain/reuse a Let's Encrypt certificate with automatic renewal or use existing certificate/key paths. If Certbot is missing, the installer offers APT installation by default or the official Snap package. APT is suitable for domain certificates; IP certificates require Certbot 5.4.0 or newer. DNS names use HTTP-01; IP certificates require Certbot 5.4.0 or newer. TCP 80 must be reachable from the Internet. A missing managed file is recreated; a manually modified or unowned file is never overwritten. Failed changes roll back the reinstallation and restore the previous managed configuration. If no managed vhost exists, the installer offers automatic Nginx setup, skip, or cancel the reinstallation and restore the previous version. Data-preserving removal leaves the templates, database, generated files, environment, state metadata, and service account for a later reinstall; it removes the dedicated managed Nginx vhost. See [docs/INSTALLER.md](docs/INSTALLER.md) before using it on a VPS.

## Development

Develop and test locally or in an isolated environment first. Do not install on the production VPS, change its reverse proxy, or route production traffic until local tests pass and deployment is explicitly approved.
