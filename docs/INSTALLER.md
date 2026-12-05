# VPS installer and operational management

This document is the source of truth for the installer, deployment, reverse-proxy integration, public Mihomo subscription endpoint, and post-install management CLI.

## Goals

Provide one repeatable installer for a clean or already-used Ubuntu Server 24.04 LTS or Debian 12/13 VPS, with or without Nginx. These are the initial supported distributions; support is not tied to a VPS provider. The installer must adapt to the host instead of assuming fixed ports, paths, domains, or Nginx layouts. It must not disturb existing 3x-ui, Nginx, subscription, or firewall configuration.

The installer downloads this project from GitHub, creates an isolated Python environment, and configures systemd. For automatic public access, it creates one standalone, installer-owned Nginx HTTPS virtual host in a dedicated file. TLS setup offers a Let's Encrypt certificate (with automatic renewal) or existing certificate/key paths supplied by the administrator. If Certbot is missing, the installer offers APT (default) or the official Snap package. APT is suitable for domain certificates; IP certificates require Certbot 5.4.0 or newer, so an older APT version may require the Snap package. DNS certificates use HTTP-01; IPv4 certificates use Certbot 5.4.0 or newer and the short-lived profile. The installer creates a temporary dedicated HTTP-01 server block for issuance, then retains only the challenge location in its managed vhost so renewals can continue. Existing Nginx virtual hosts are never edited or stopped. TCP 80 must be reachable from the public Internet; a local socket check cannot prove provider/firewall reachability, so the ACME challenge is the final verification. The installer does not change firewall rules. Existing-certificate mode asks for full-chain and private-key paths.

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

After the local health check, the installer offers three choices: create a dedicated Nginx HTTPS virtual host, skip web-server configuration, or cancel the installation. Automatic mode offers a Let's Encrypt certificate or an existing certificate. The Let's Encrypt option offers to install Certbot from APT by default or from Snap (and snapd from APT when required), creates a dedicated HTTP-01 webroot challenge server block, obtains or reuses the certificate, validates expiry and exact domain/IP SAN, and then creates `/etc/nginx/sites-available/mihomo-sub-generator.conf` and its symlink in `sites-enabled`. It never inserts locations into another server block. If Nginx is missing, the installer offers to install and start the package after explicit consent, then continues with the dedicated vhost setup. If automatic setup cannot be completed safely, the installer offers skip or cancel. Skip is a successful installation: the service remains active on loopback and manual proxy instructions are printed. The top-level lifecycle menu distinguishes a fresh install from reinstall and removal; it never silently treats an existing installation as a new deployment.

Before any system changes, the interactive entry point shows a lifecycle menu: install, remove, reinstall, or exit. A fresh install is refused when managed paths already exist. Reinstall opens two modes. Reinstall while preserving data rebuilds the application and virtual environment, retains the database, generated files, administrator credentials, application secrets and local templates, and generates a new loopback port and secret UI path. Clean reinstall also rebuilds the runtime and generates a new port/path, but resets the database, generated files, local templates, administrator credentials and application secrets. Both reinstall modes let the administrator keep the saved IP/domain target or choose a different public IPv4/domain; this choice is independent of whether application data is preserved. The new target is validated before deployment, and domain mode performs the DNS-to-VPS IPv4 advisory check. If a standalone installer-managed Nginx vhost exists, Reinstall updates that dedicated file to the newly generated loopback port and secret path. When the target changes, TLS setup offers to obtain/reuse a Let's Encrypt certificate or use an existing certificate and key for the new target; the new configuration is validated before it is activated. When the target stays the same and the saved certificate is managed by Certbot, Reinstall checks the renewal timer and asks Certbot to renew the certificate only if it is due; it never forces renewal. If the managed file is missing, the installer recreates it; if it was manually modified or its ownership cannot be proven, the operation stops rather than overwriting it. If no managed vhost exists, the installer offers automatic setup, skip, or cancel. A failed vhost update restores the previous managed file and the whole reinstallation restores the previous application runtime and state. The systemd unit, environment and state are updated, and a root-only rollback snapshot is kept before any changes. Removal offers a second menu: full removal or removal while preserving data. Preserving data removes the service, runtime code/venv, and managed Nginx route, but retains the application templates, database, generated files, environment, state metadata, and service account so reinstall can restore the runtime. Full removal deletes those retained files and the service account after verifying the installer-managed unit and Nginx route. The Nginx package and administrator-provided certificate remain host resources after application removal; only the dedicated generator vhost file and its symlink are removed. Removal is refused if the managed vhost content or symlink was changed manually.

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

### Automatic Nginx integration

Automatic mode creates an isolated Nginx virtual host for the generator. Nginx must be installed and active. TLS setup then offers to obtain a new certificate or use an existing certificate and matching private key for the selected IP or domain.

- If Nginx is missing, automatic mode offers to install and start the Nginx package after explicit consent. Certbot is installed only after explicit consent; the installer does not install Certbot in skip mode.
- The installer writes only `/etc/nginx/sites-available/mihomo-sub-generator.conf` and creates `/etc/nginx/sites-enabled/mihomo-sub-generator.conf` as a symlink to it.
- The file contains a dedicated `server` block listening on HTTPS port 443 and proxies only the random administrative path to the application's loopback port.
- TLS setup offers a Let's Encrypt certificate or an existing certificate. The Let's Encrypt path offers Certbot from APT by default or Snap after consent, uses HTTP-01 webroot validation, and retains the ACME challenge location for automatic renewal. IP certificates require Certbot 5.4.0+ and the short-lived profile. The existing-certificate option asks for absolute paths to a full-chain certificate and matching private key. Both paths validate expiry and exact SAN match. Nginx configuration testing verifies that the private key matches the certificate.
- Before creating or updating the file, the installer checks active HTTPS server blocks for exact, wildcard, and regex name conflicts. An ambiguous/conflicting target is rejected; existing vhosts are never edited.
- The installer writes atomically, runs `nginx -t`, reloads Nginx, and checks the local HTTPS route. If any step fails, the previous dedicated config and symlink are restored.
- If the dedicated file is missing during Reinstall, it is recreated. If it exists but is not recorded as installer-owned, or has been manually changed, the installer refuses to overwrite or delete it.
- Skip mode does not configure Nginx or Certbot; the application remains available only on loopback.
- The installer never modifies UFW, nftables, iptables, or provider firewall rules.

### Nginx package and configuration ownership

Nginx package installation and application-route ownership are separate decisions:

- If the Nginx executable is available, the installer does not install or replace the package.
- If it is unavailable and automatic integration was explicitly selected, the installer asks for consent before installing the distro Nginx package. It does not install Nginx merely because the package is absent.
- If a saved legacy include-based route exists but the Nginx executable has disappeared, Reinstall offers the package installation before touching the application and then stops so the legacy route can be inspected before retrying. For the current standalone vhost format, Reinstall can install the missing Nginx package after consent and then restore the dedicated vhost from saved certificate paths.
- The installer never removes Nginx during application removal or uninstall. The package can continue serving other sites.
- The application vhost is considered installer-managed only when `install.json` records its exact config path, enabled symlink path, certificate/key paths, target, port, and UI path, and the file content still exactly matches the generated configuration.
- The installer updates or removes only that verified dedicated file and symlink. Existing Nginx virtual hosts and unrelated files are never edited. A manually changed managed file or unsafe symlink causes the operation to stop.
- Ownership is not inferred from a filename alone: the saved state paths and exact generated-content comparison must both match.
- During Reinstall, the vhost is synchronized even when the administrator keeps the same public target, because the application port and secret path are regenerated. If the target changes, new certificate/key paths are requested. If the managed file is absent, it is recreated; if ownership cannot be proven, the operation aborts and restores the previous application state. When changing the target, TLS setup offers to obtain/reuse a Let's Encrypt certificate or use existing certificate and private-key paths.

## Installer questions

The interactive installer must ask for:

1. Administrative web username.
2. Administrative web password, entered without echo and never placed in shell history or command-line arguments.
3. Public global IPv4 address or a fully qualified DNS domain name.
4. Choice of automatic web setup (reuse a compatible existing Nginx HTTPS site), skipping web setup, or cancelling the installation.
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

Automatic web setup creates a dedicated installer-owned Nginx HTTPS virtual host:

1. If Nginx is missing, offer to install and start it only after explicit user consent.
2. Offer TLS setup choices: obtain/reuse a Let's Encrypt certificate or use existing certificate and private-key paths. For Let's Encrypt, offer Certbot installation if absent, verify local TCP 80 occupancy, reject HTTP server-name conflicts, use HTTP-01 webroot validation, and validate the resulting certificate's expiry and exact SAN match. IP certificates require Certbot 5.4.0 or newer and the short-lived profile. Existing certificates are also validated for expiry and exact SAN match.
3. Create only the dedicated file `/etc/nginx/sites-available/mihomo-sub-generator.conf` and the symlink `/etc/nginx/sites-enabled/mihomo-sub-generator.conf`.
4. Reject exact, wildcard, and regex HTTP/HTTPS `server_name` conflicts. Never edit or reuse an existing server block.
5. Validate with `nginx -t`, reload Nginx, and check the HTTPS route. Restore the previous dedicated file/symlink on failure.
6. During Reinstall, always synchronize the managed vhost with the newly generated port and UI path, even when the public target is unchanged.
7. If the dedicated config is missing, recreate it. If it is unowned or manually modified, refuse to overwrite or delete it.
8. Skip mode must not configure Nginx or Certbot.
9. Never modify UFW, nftables, iptables, or provider firewall settings.

The application itself always listens only on `127.0.0.1`; the generated UI route proxies only the random secret path. Let's Encrypt certificates are renewed by Certbot's package timer; if no supported timer is active, the installer offers to enable the package-provided timer. A deploy hook reloads Nginx only after successful renewal. The installer never forces renewal, revokes certificates, deletes Certbot accounts, or removes Certbot. Uninstall retains host-level certificate material; because the application-owned HTTP challenge route is removed with the application vhost, automatic renewal for that certificate will not work until the managed route is installed again.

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
- Existing-host certificates remain managed by the host's current tooling. Certificate renewal remains administrator-managed until automatic renewal is implemented.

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

Python dependencies must be installed in the application's isolated virtual environment; do not modify the system Python environment or rely on PEP 668 overrides. Certbot is a host-level dependency used only when Let's Encrypt is selected; it is not installed or invoked in skip mode. Nginx paths and service behavior must be discovered from the running system rather than hard-coded by distribution.

## Safe execution and rollback

- Require root for installation and system-level management actions.
- Support a preflight/check mode that makes no changes.
- Detect the distribution from `/etc/os-release` and the architecture. Initially support Ubuntu Server 24.04 LTS and Debian 12 (Bookworm) and Debian 13 (Trixie), on amd64 and arm64. Use APT on both distributions, but do not assume identical package versions, package availability, default paths, service defaults, or Python versions. Unsupported releases, derivatives, architectures, or init systems must be rejected with a clear message rather than partially modified.
- Check required tools, package manager, Nginx, systemd, local TCP listeners on ports 80/443, Certbot presence/version, DNS/IP routing, disk space, and existing paths before mutation. The local port check does not prove external reachability of TCP 80; the HTTP-01 challenge performs that verification.
- Make changes in small stages and maintain a transaction log of files/services touched.
- Back up Nginx configuration and application state before changes.
- Validate generated environment, systemd unit, existing TLS certificate SAN, Nginx configuration, and health endpoint before reporting success.
- Roll back only changes made by this installer; never restore over unrelated concurrent administrator changes without detecting the conflict.
- Do not automatically modify UFW/iptables/nftables. Public HTTPS access requires inbound TCP 443. Let's Encrypt HTTP-01 additionally requires inbound TCP 80 to reach this VPS. The installer does not change firewall or provider rules.

## Interactive install, reinstall and removal

The bootstrap command opens the lifecycle menu before installing packages or changing the host:

1. Install — allowed only when no managed installation paths are present.
2. Remove — opens a second menu:
   - Full removal deletes the application, systemd unit, dedicated account/group, configuration, secrets, database and generated files.
   - Remove while preserving data deletes the application code, virtual environment and systemd unit, but keeps the dedicated account, configuration, secrets, database, generated files and local templates. A later reinstall retains the saved credentials but generates a new port and URL path.
3. Reinstall — opens two modes: preserve data (retain database, generated files, credentials, secrets and local templates) or clean reinstall (reset those items and create new credentials/secrets). Both modes generate a new internal port and secret UI path, and both let the user keep or change the saved IP/domain target. Changing the publication target does not require resetting application data. A verified installer-managed Nginx route is updated for the new port/path or moved to the newly selected target; a failed move rolls back the reinstallation and restores the previous route. If no route is recorded, the user is offered automatic setup, skip, or cancel the reinstallation and restore the previous version.

Full removal requires the typed word `REMOVE`; clean reinstall requires the typed word `CLEAN`; preserve-data reinstall requires an explicit yes/no confirmation. Before either operation, the installer creates a root-only snapshot under `/var/backups/mihomo-sub-generator/`. The backup is retained after a successful operation; it contains sensitive configuration and must remain accessible only to root.

Implementation note: the lifecycle menu is orchestration, not a second implementation of deployment operations. First install and both reinstall modes share source validation, application-payload deployment, venv creation, systemd activation and local health checking. First install and clean reinstall share fresh environment generation; preserve-data reinstall updates only the retained environment's base path. Preserve-data removal and reinstall share the same runtime-payload removal operation; clean reinstall uses the shared persistent-data reset operation. Both removal modes use one verified uninstall operation with a preserve/full policy. Reinstall deliberately does not call uninstall followed by install: it takes a protected snapshot and applies the shared operations inside its own rollback transaction, so a failed rebuild can restore the previous application, data, service and managed route. Standalone Nginx vhost generation is also a shared operation; install and reinstall use the same certificate validation, ownership checks, atomic update, and rollback implementation.

Lifecycle actions validate installer state, environment-file ownership and permissions, the dedicated account, and the managed systemd unit before changing anything. A systemd unit with manual edits, unsafe symlinks, mismatched ownership, incomplete state, or an Nginx vhost that no longer exactly matches the installer-generated version causes the operation to stop rather than overwrite administrator changes. Nginx removal is validated with `nginx -t` and reloaded before application files are deleted. If restoration fails, removal is aborted and the application is left in place. Both removal modes remove only the verified dedicated application vhost file and its symlink; the Nginx package and administrator-provided certificate remain in place. Preserve-data removal retains the domain/IP, prior port/path and credentials as saved data; the next reinstall generates a new port/path and updates or recreates the dedicated vhost using the saved certificate for the same target. Clean reinstall can choose a new public IP/domain and resets application data, credentials, secrets and local templates. A new target offers the TLS choice: obtain/reuse a Let's Encrypt certificate or provide existing certificate and private-key paths matching that IP/domain.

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
3. **Nginx integration** — standalone managed vhost creation/update, certificate validation, conflict detection, safe refusal, and rollback.
4. **Public Mihomo delivery** — Sub ID resolver, unauthenticated YAML endpoint, UA routing, strict non-interception of all other formats.
5. **Management CLI** — status, lifecycle, logs, update, access, panel checks, backup/restore, uninstall.
6. **Integration testing and deployment guide** — clean Ubuntu 24.04 and Debian 12/13 VM tests, pre-existing Nginx/3x-ui tests on both distributions, IPv4/IPv6 cases, renewal tests, rollback tests, manual production approval. IP and domain integration paths require runtime testing on disposable Ubuntu 24.04 and Debian 12/13 VMs before production use.

No production VPS changes are part of repository development.
