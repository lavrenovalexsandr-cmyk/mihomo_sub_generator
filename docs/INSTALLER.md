# VPS installer and operational management

This document is the source of truth for the installer, deployment, reverse-proxy integration, public Mihomo subscription endpoint, and post-install management CLI.

## Goals

Provide one repeatable installer for a clean or already-used Ubuntu Server 24.04 LTS or Debian 12/13 VPS, with or without Nginx. These are the initial supported distributions; support is not tied to a VPS provider. The installer must adapt to the host instead of assuming fixed ports, paths, domains, or Nginx layouts. It must not disturb existing 3x-ui, Nginx, subscription, or firewall configuration.

The installer downloads this project from GitHub, creates an isolated Python environment, and configures systemd. For automatic public access, it reuses an existing Nginx HTTPS server and certificate when Nginx is already installed. Only on a host without Nginx, and only after explicit confirmation to install it, does it provision a dedicated Nginx HTTPS virtual host and Let's Encrypt certificate with automatic renewal. It never installs Caddy or Docker.

### One-command bootstrap

For disposable testing of the current pull-request branch, run the following from a root shell:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/lavrenovalexsandr-cmyk/mihomo_sub_generator/feature/vps-installer/install.sh)
```

The small `install.sh` bootstrap downloads the branch archive from GitHub, verifies that the expected application files are present, extracts it into a private temporary directory, and starts the interactive Python installer. It does not require Git and removes the temporary source directory on exit. This branch URL is for testing only; the stable public command will use a tagged release or `main` after the installer is approved.

Production deployment is a separate, explicitly approved action. Development and tests must not modify the production VPS.

## Fixed architecture

### Application process

- Install application code under `/opt/mihomo-sub-generator`.
- Run under a dedicated unprivileged system account.
- Bind Uvicorn only to `127.0.0.1:<random-free-port>`.
- Select a random candidate port, verify it is available, then bind and verify again when starting the service. Persist the selected port; do not silently change it on updates.
- Use systemd for startup, restart, status, and journal logs.
- Store mutable state under `/var/lib/mihomo-sub-generator`; store root-owned deployment configuration/secrets under `/etc/mihomo-sub-generator` with restrictive permissions.
- Keep generated output, SQLite, API token, encryption key, session/CSRF secrets, templates, and access settings out of the public web root.
- Set `APP_COOKIE_SECURE=true` for HTTPS deployments.
- Preserve all deployment state on application updates.

### Core application deployment

The first deployment stage is implemented in `scripts/installer/core.py`.

Run it from the repository root:

```bash
python3 -m scripts.installer.core
```

The default invocation is a read-only plan. To perform the initial deployment, run:

```bash
sudo python3 -m scripts.installer.core --apply
```

The apply mode asks for explicit confirmation, refreshes APT indexes and installs `python3-venv`, then prompts for the administrative username, password (without terminal echo), and public access target: public IPv4 address or DNS domain. Domain names are normalized to ASCII IDNA form and must resolve in DNS before deployment continues. The password is never accepted as a command-line argument.

The core stage:
- refuses unsupported OS releases/architectures and refuses to overwrite any existing application paths, system account, or systemd unit;
- creates the dedicated `mihomo-sub-generator` system user/group;
- deploys application code under `/opt/mihomo-sub-generator`;
- refreshes the configured APT package indexes, installs the distro `python3-venv` package if needed, then creates a Python virtual environment and installs the pinned application requirements there, without changing system Python;
- creates mutable data under `/var/lib/mihomo-sub-generator`;
- creates root-managed configuration under `/etc/mihomo-sub-generator`;
- generates independent session, CSRF, Fernet encryption, and internal subscription-proxy secrets;
- writes the admin credentials and secrets to a root-owned, group-readable-only-by-the-service environment file (`0640`), and keeps non-secret installation metadata in a separate `0600` state file;
- chooses an available high loopback port and generates a random UI path;
- creates a hardened systemd service bound only to `127.0.0.1`, enables it, verifies that systemd reports it active, and checks the local `/health` endpoint over loopback.

If deployment fails after changes begin, the stage attempts to stop/disable the service, remove only the paths it created, and remove the dedicated account/group. Existing unrelated paths are never used as rollback targets.

After the local health check, the installer offers three choices: configure automatically, skip web-server configuration, or cancel the installation. Automatic mode reuses an existing compatible Nginx HTTPS site when Nginx is already installed. If Nginx is absent, it asks permission to install Nginx and then provisions TLS with Certbot. If automatic setup cannot be completed safely, the installer offers skip or cancel. Skip is a successful installation: the service remains active on loopback and manual proxy instructions are printed. The top-level lifecycle menu distinguishes a fresh install from reinstall and removal; it never silently treats an existing installation as a new deployment.

Before any system changes, the interactive entry point shows a lifecycle menu: install, remove, reinstall, or exit. A fresh install is refused when managed paths already exist. Reinstall opens two modes. Reinstall while preserving data rebuilds the application and virtual environment, retains the database, generated files, administrator credentials, application secrets and local templates, and generates a new loopback port and secret UI path. Clean reinstall also rebuilds the runtime and generates a new port/path, but resets the database, generated files, local templates, administrator credentials and application secrets. Preserve-data mode retains the saved domain/IP. Clean reinstall asks for a new public IP/domain target and does not issue or replace certificates. If a verified managed Nginx route exists and the access target is unchanged, only its route include is atomically updated to the new port/path. If clean reinstall selects a different target, the old managed route is safely removed before the new target is configured; the new target must already have a compatible HTTPS server and certificate. The original server block and unrelated locations are left untouched. If no managed route exists, the installer offers automatic integration, skip, or cancel the reinstallation and restore the previous application version. The systemd unit, environment and state are updated, and a root-only rollback snapshot is kept before any changes. Removal offers a second menu: full removal or removal while preserving data. Preserving data removes the service, runtime code/venv, and managed Nginx route, but retains the application templates, database, generated files, environment, state metadata, and service account so reinstall can restore the runtime. Full removal deletes those retained files and the service account after verifying the installer-managed unit and Nginx route. If TLS was provisioned by this installer, its independent Nginx virtual host, certificate, Certbot environment, and renewal timer remain host-level resources after application removal; the application route is removed. Nginx removal is refused if either managed route file or the original server configuration has been changed manually.

The generated service environment contains credentials and secrets. Do not copy it into tickets, chat, shell output, or backups without the separate backup encryption design.

## Public access

The installer accepts either a public IPv4 address or a DNS domain for the administrative UI. The UI host and the 3x-ui standard subscription host are separate integration targets: the subscription integration must derive the latter from the effective `subURI` (or its fallback) rather than assuming it matches the UI host. Both modes use:

- Nginx as the public reverse proxy.
- HTTPS on public TCP port 443, using the certificate already configured for the selected hostname or IP.
- A random private application port on loopback.
- A separately generated random web-interface path. The path is persisted and remains unchanged across updates.
- No direct firewall exposure of the application port.

The random web UI path is not a substitute for authentication. The administrative login remains mandatory.

The generator UI path, public Mihomo subscription handling, 3x-ui standard `subPath`, and 3x-ui personal `subClashPath` are distinct concepts. Never rewrite or randomize the panel's existing subscription paths.

### Automatic Nginx and TLS provisioning

The installer has two mutually exclusive automatic HTTPS paths. Certificate provisioning is deliberately limited to a fresh Nginx installation performed by this installer.

- If Nginx is already installed, automatic mode reuses exactly one matching active HTTPS server and its existing certificate. It never installs Certbot, issues or renews certificates, starts Nginx, or changes the host's certificate lifecycle. The selected server must pass the checks below.
- If Nginx is not installed, automatic mode asks for explicit confirmation before installing the distribution's `nginx` package. Only after the user accepts does the installer configure Nginx and provision TLS with Certbot.
- If the user skips web setup, neither Nginx nor Certbot is installed or configured. The application remains available only on loopback.
- If Nginx installation is declined, or automatic provisioning fails, the user may continue with the application local-only or cancel installation.
- The installer never modifies UFW, nftables, iptables, or provider firewall rules. Public certificate issuance and HTTPS access require inbound TCP 80 and 443 to be reachable.

For a newly installed Nginx host:

- Domain mode creates a dedicated HTTP-01 challenge and HTTPS virtual host for the requested FQDN. It refuses an exact hostname, alias, or wildcard conflict and does not edit unrelated virtual hosts.
- IP mode is limited to a public global IPv4 address. Because an IP literal does not provide a usable TLS SNI name, the certificate is installed on the IPv4 default HTTPS server. This mode proceeds only on a demonstrably fresh Nginx topology: no custom `conf.d` files, no custom enabled sites, no existing HTTPS listener, and only the distribution's stock default site (or no enabled site). If the stock default site must be disabled, the installer restores it on failure.
- Certbot runs in an isolated Python virtual environment. Certificate configuration, work files, logs, and the HTTP-01 webroot use application-specific paths rather than the host-wide Certbot store.
- Domain mode performs a Let's Encrypt staging issuance before production issuance. IP mode requires Certbot 5.4 or newer and requests the Let's Encrypt `shortlived` profile with an IP SAN.
- A deploy hook validates Nginx configuration before reload. A systemd timer checks renewal daily; the renewal service uses the same isolated Certbot configuration.
- The application remains bound to `127.0.0.1`; Nginx is the only public listener. The generated UI route proxies only the random secret path.

For an already-installed Nginx host, automatic integration remains conservative:

- Nginx must already be active and pass `nginx -t`.
- Domain mode requires exactly one existing HTTPS server with an exact `server_name` match. IP mode requires the existing IPv4 `default_server` HTTPS block.
- The selected block must have one inspectable certificate whose SAN contains the exact requested DNS name or IP address.
- The installer backs up the selected server file, adds a managed include for the secret-path route, tests the configuration, reloads Nginx, and performs a local HTTPS health check. On failure it restores the exact backup.
- It does not create vhosts, ACME challenge locations, listeners, redirects, certificates, renewal timers, or firewall rules in this existing-Nginx path.


## Installer questions

The interactive installer must ask for:

1. Administrative web username.
2. Administrative web password, entered without echo and never placed in shell history or command-line arguments.
3. Public global IPv4 address or a fully qualified DNS domain name.
4. Choice of automatic web setup (provision Nginx and TLS only when Nginx is absent; otherwise reuse an existing HTTPS site), skipping web setup, or cancelling the installation.
6. Whether to enable 3x-ui Clash/Mihomo Auto-detect when it is found disabled. The installer must explain the setting and exact action before changing anything.

The installer generates independent random values for:
- internal Uvicorn port;
- administrative web URL path;
- session signing secret;
- CSRF secret;
- Fernet encryption key;
- Nginx-to-application internal subscription proxy token.

The installer also sets `APP_BASE_PATH` to the random administrative UI path. Local development may leave it empty.

Do not reuse one secret for multiple purposes. Do not print secret values after setup.

## Nginx integration requirements

Automatic web setup selects its behavior from the host state at the time of a fresh application install:

1. If `/usr/sbin/nginx` already exists, treat Nginx and its certificate lifecycle as administrator-managed. Do not install Certbot, issue or renew certificates, start or enable Nginx, or create a virtual host. Reuse exactly one matching active HTTPS server and add only the managed secret-path route after verifying the certificate SAN.
2. If Nginx is absent, ask for explicit permission to install the distribution's `nginx` package. Only after confirmation may the installer configure a new Nginx HTTPS site and issue a certificate.
3. If web setup is skipped, do not install Nginx or Certbot and do not configure any web-server resources.
4. Never modify UFW, nftables, iptables, or provider firewall settings. HTTP-01 issuance and public HTTPS access require inbound TCP 80 and 443 to be reachable.

Fresh Nginx provisioning is mode-specific:

- **Domain mode:** validate the public DNS name, refuse an exact hostname, alias, or wildcard conflict, then create an isolated HTTP-01 challenge vhost and a dedicated HTTPS vhost. Unrelated existing virtual hosts are not edited.
- **IP mode:** accept only a public global IPv4 address. Because IP literals do not provide a usable TLS SNI value, configure the certificate on the IPv4 default HTTPS server. Proceed only on a demonstrably fresh Nginx topology: no custom `conf.d` files, no custom enabled sites, no existing HTTPS listener, and only the distribution's stock default site (or no enabled site). Ask before disabling the stock default site and restore it on failure.
- Certbot runs in an isolated Python virtual environment with app-specific certificate configuration, work, logs, and HTTP-01 webroot. Domain mode verifies a staging issuance before production issuance. IP mode requires Certbot 5.4 or newer and uses the Let's Encrypt `shortlived` profile with an IP SAN.
- Verify the issued certificate SAN, validate the Nginx configuration, reload Nginx, and probe the HTTPS login endpoint before reporting success. A deploy hook repeats the Nginx test before reload after renewal. A dedicated systemd timer checks renewal daily.

When Nginx already exists, the selected HTTPS server must be active and pass `nginx -t`. Domain mode requires one exact `server_name` match; IP mode requires the existing IPv4 `default_server` HTTPS block. The selected block must have one inspectable certificate whose SAN contains the exact requested DNS name or IP address. Back up the selected server file before inserting the managed route include, preserve ownership and permissions, validate before reload, and restore the exact backup on failure. Do not replace root or unrelated locations.

The application itself always listens only on `127.0.0.1`; the generated UI route proxies only the random secret path. Existing-Nginx and skip paths must not invoke Certbot or change certificate renewal.

## 3x-ui and subscription integration

### Read-only panel discovery

Use the configured 3x-ui API URL/path and Bearer API token. Read clients and `setting/all`; do not log the token or raw response. The uploaded sanitized API sample only contains `clients` and `inbounds`; it does not establish current subscription paths or Auto-detect state. The live `setting/all` response is authoritative.

Inspect at least:
- `subEnable`
- `subPath`
- `subClashEnable`
- `subClashPath`
- `subClashAutoDetect`
- `subClashUserAgentRegex`

If Clash/Mihomo output or Auto-detect is disabled, show the current state and offer the user an explicit action. Do not silently mutate 3x-ui settings. Do not overwrite any panel setting or custom User-Agent regex without showing the exact proposed change and receiving confirmation.

### One shared subscription URL

The user copies the selected client's ordinary 3x-ui subscription URL from the generator UI and imports it into ClashMi. The panel's `subURI`, when non-empty, is the authoritative public base URL; otherwise the URL is assembled from `subDomain`, `subPort`, TLS settings, and `subPath`. The installer must inspect the actual resulting URL rather than assume that the public path is always the literal `subPath`. The client's User-Agent is sent with the HTTP request; there is no separate negotiation between the generator and the panel.

Nginx intercepts only verified ClashMi/Mihomo User-Agent requests to the actual standard subscription URL path and proxies those requests to the generator's internal Mihomo handler. The matched path is derived from the effective `subURI` (or its `subPath` fallback), not guessed. The User-Agent must be confirmed from a real ClashMi request; do not rely solely on a guessed regex or on a generic default.

All non-matching requests continue to the original 3x-ui subscription handler unchanged: browser info pages, raw/Base64 clients, and other supported formats must retain their previous behavior.

### Public Mihomo handler

- This endpoint is intentionally unauthenticated because client applications refresh it without a browser login.
- It receives the Sub ID from the standard subscription path.
- It reads current panel clients and matches the Sub ID to exactly one enabled client.
- Unknown, disabled, missing, or duplicate Sub IDs fail closed; never guess a client.
- It renders the selected local YAML template using only the existing explicit marker whitelist. YAML is not parsed or restructured.
- It uses the client's personal Clash/Mihomo URL built from the panel's explicit `subClashPath` for the template's Proxy Provider. This must not point back to the intercepted standard `subPath`, avoiding recursion.
- The public handler returns YAML with an appropriate content type and `Cache-Control: no-store`. The loopback endpoint requires a separate high-entropy `X-Generator-Internal-Token` header set by the managed Nginx location. Disable Uvicorn access logging and Nginx access logging for this subscription location so Sub IDs are not written to logs.
- Do not log Sub IDs, tokens, full subscription URLs, User-Agent values if they contain identifiers, or generated YAML.
- The web login remains required for every administrative page and action.

### Routing and Happ compatibility

- `templates/by_Lavrenov.yaml` is the routing source of truth.
- Do not parse, rewrite, optimize, or merge its routing rules.
- Keep Happ Header Auto-Detection separate from 3x-ui's `subClashAutoDetect`.
- Do not alter Happ routing, replace the user's Happ YAML, or enable RoscomVPN automatically.
- The public Mihomo endpoint is separate from the random administrative UI path and from the panel's own Clash path.

## Persistent configuration and updates

Updates must preserve:
- admin username/password;
- session, CSRF, encryption, and internal proxy secrets;
- encrypted 3x-ui API token and SQLite database;
- selected templates and local template files;
- internal port and random UI path;
- access mode, domain/IP, and Nginx integration metadata;
- Existing-host certificates remain managed by the host's current tooling. Certificates provisioned by the installer are renewed by its dedicated Certbot systemd timer.

An update must not re-run first-install prompts, rotate secrets, choose a new port/path, overwrite user templates, or reset the database.

Use atomic file replacement, restrictive permissions, and a rollback path. Back up state before schema migrations or destructive operations.

## Management CLI

Install a command named `mihomo-sub-generator`. It must be runnable at any time and provide an interactive menu similar in usability to 3x-ui:

1. Installation information: version, service state, internal port, public URL/path, and access mode.
2. Application management: start, stop, restart, status, recent logs, update.
3. Access settings: change web credentials, internal port, UI path, or domain/IP mode. Certificate changes remain external.
4. 3x-ui integration: connection check, subscription setting inspection, Auto-detect state, guided opt-in to enable it.
5. Backup and restore: configuration, database, templates, and required encryption material; warn that losing the encryption key makes the stored API token unreadable.
6. Uninstall: show exactly what will be removed; preserve user data by default and require explicit confirmation for deletion.
7. Exit.

The CLI must not expose secrets in normal status output. Logs must be redacted. Update and uninstall must not remove persistent data unless the user explicitly chooses to do so.

## Supported operating systems and package handling

Initial supported targets:

| Distribution | Release | Architectures | Package manager |
|---|---|---|---|
| Ubuntu Server | 24.04 LTS | amd64, arm64 | APT |
| Debian | 12 (Bookworm), 13 (Trixie) | amd64, arm64 | APT |

Do not infer support for other Debian/Ubuntu releases or derivatives from a matching package manager. Check `/etc/os-release`, architecture, systemd, and required package capabilities before making changes. Keep distribution-specific package names and version constraints in a small compatibility layer rather than scattering OS checks throughout the installer.

Python dependencies must be installed in the application's isolated virtual environment; do not modify the system Python environment or rely on PEP 668 overrides. Certbot is installed and invoked only when the user explicitly authorizes installation of Nginx on a host where Nginx is absent and chooses automatic web setup. Existing-Nginx and skip paths do not invoke ACME tooling. Nginx paths and service behavior must be discovered from the running system rather than hard-coded by distribution.

## Safe execution and rollback

- Require root for installation and system-level management actions.
- Support a preflight/check mode that makes no changes.
- Detect the distribution from `/etc/os-release` and the architecture. Initially support Ubuntu Server 24.04 LTS and Debian 12 (Bookworm) and Debian 13 (Trixie), on amd64 and arm64. Use APT on both distributions, but do not assume identical package versions, package availability, default paths, service defaults, or Python versions. Unsupported releases, derivatives, architectures, or init systems must be rejected with a clear message rather than partially modified.
- Check required tools, package manager, Nginx, systemd, ports 80/443, DNS/IP routing, disk space, and existing paths before mutation.
- Make changes in small stages and maintain a transaction log of files/services touched.
- Back up Nginx configuration and application state before changes.
- Validate generated environment, systemd unit, issued or reused TLS certificate SAN, Nginx configuration, and health endpoint before reporting success.
- Roll back only changes made by this installer; never restore over unrelated concurrent administrator changes without detecting the conflict.
- Do not automatically modify UFW/iptables/nftables. Report that public HTTPS access requires inbound TCP 443; this application does not require TCP 80 for certificate issuance.

## Interactive install, reinstall and removal

The bootstrap command opens the lifecycle menu before installing packages or changing the host:

1. Install — allowed only when no managed installation paths are present.
2. Remove — opens a second menu:
   - Full removal deletes the application, systemd unit, dedicated account/group, configuration, secrets, database and generated files.
   - Remove while preserving data deletes the application code, virtual environment and systemd unit, but keeps the dedicated account, configuration, secrets, database, generated files and local templates. A later reinstall retains the saved credentials but generates a new port and URL path.
3. Reinstall — opens two modes: preserve data (retain database, generated files, credentials, secrets and local templates) or clean reinstall (reset those items and create new credentials/secrets). Both modes generate a new internal port and secret UI path. Preserve-data mode retains the saved domain/IP; clean reinstall asks for a new public IP/domain target and does not issue or replace certificates. A verified managed Nginx route is updated when the target is unchanged, or safely removed and recreated when clean reinstall selects a different target; if no route is recorded, the user is offered automatic setup, skip, or cancel the reinstallation and restore the previous version.

Full removal requires the typed word `REMOVE`; clean reinstall requires the typed word `CLEAN`; preserve-data reinstall requires an explicit yes/no confirmation. Before either operation, the installer creates a root-only snapshot under `/var/backups/mihomo-sub-generator/`. The backup is retained after a successful operation; it contains sensitive configuration and must remain accessible only to root.

Implementation note: the lifecycle menu is orchestration, not a second implementation of deployment operations. First install and both reinstall modes share source validation, application-payload deployment, venv creation, systemd activation and local health checking. First install and clean reinstall share fresh environment generation; preserve-data reinstall updates only the retained environment's base path. Preserve-data removal and reinstall share the same runtime-payload removal operation; clean reinstall uses the shared persistent-data reset operation. Both removal modes use one verified uninstall operation with a preserve/full policy. Reinstall deliberately does not call uninstall followed by install: it takes a protected snapshot and applies the shared operations inside its own rollback transaction, so a failed rebuild can restore the previous application, data, service and managed route. Automatic Nginx integration is also a shared operation; install and reinstall do not maintain separate TLS or route implementations.

Lifecycle actions validate installer state, environment-file ownership and permissions, the dedicated account, and the managed systemd unit before changing anything. A systemd unit with manual edits, unsafe symlinks, mismatched ownership, incomplete state, or an Nginx route that no longer exactly matches the installer-managed version causes the operation to stop rather than overwrite administrator changes. Nginx restoration is validated with `nginx -t` and reloaded before application files are deleted. If restoration fails, removal is aborted and the application is left in place. Both removal modes remove the verified managed application route. If TLS was provisioned on a fresh host, its standalone Nginx virtual host, certificate, Certbot environment, and renewal timer remain in place with the application route removed; Nginx stays installed and serves no application content at the root. Preserve-data removal retains the domain/IP, prior port/path and credentials as saved data; the next reinstall generates a new port/path and updates or offers to recreate the application route using the existing certificate. Clean reinstall asks for a new public IP/domain target and resets application data, credentials, secrets and local templates; it does not issue or modify certificates. A new target can use automatic routing only if a matching HTTPS server and certificate already exist.

The bootstrap downloads the installer source into a temporary directory, so the lifecycle menu is available both for a first install and for later reinstall/removal operations. Use the same supported branch/release source when running it again.

## Running the test suite

The test suite is a development task and is intentionally separate from the production VPS installer. Do not install pytest into the application's production virtual environment.

From a repository checkout, run:

```bash
python3 scripts/run_tests.py -q
```

The helper creates or reuses the repository-local `.venv`, installs the application requirements and `requirements-dev.txt` (pytest) into that isolated environment, and invokes pytest there. It does not change system Python or install OS packages. The `.venv` directory is ignored by Git.

To recreate the environment:

```bash
python3 scripts/run_tests.py --recreate -q
```

On minimal Ubuntu 24.04 / Debian 12/13 images without venv support, install the OS prerequisite once:

```bash
sudo apt-get update
sudo apt-get install -y python3-venv
```

Then rerun the test helper. The production installer separately installs `python3-venv` for the application runtime; it does not install pytest or development dependencies on the VPS.

## Development milestones

1. **Specification and safe bootstrap** — this document, repository layout, Ubuntu/Debian preflight checks, installation state model, and tests.
2. **Core installation** — dedicated user, Python venv, persistent directories, environment/secrets, systemd service, random loopback port and UI path.
3. **Nginx and TLS** — conditional Nginx installation, domain/IP certificate provisioning on fresh hosts, automatic renewal, existing-HTTPS reuse, managed route integration, safe refusal, and rollback.
4. **Public Mihomo delivery** — Sub ID resolver, unauthenticated YAML endpoint, UA routing, strict non-interception of all other formats.
5. **Management CLI** — status, lifecycle, logs, update, access, panel checks, backup/restore, uninstall.
6. **Integration testing and deployment guide** — clean Ubuntu 24.04 and Debian 12/13 VM tests, pre-existing Nginx/3x-ui tests on both distributions, IPv4/IPv6 cases, renewal tests, rollback tests, manual production approval. Both IP and domain TLS provisioning paths require clean-host runtime testing on disposable Ubuntu 24.04 and Debian 12/13 VMs before production use.

No production VPS changes are part of repository development.
