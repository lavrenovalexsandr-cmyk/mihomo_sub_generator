# VPS installer and operational management

This document is the source of truth for the installer, deployment, reverse-proxy integration, public Mihomo subscription endpoint, and post-install management CLI.

## Goals

Provide one repeatable installer for a clean or already-used Ubuntu Server 24.04 LTS or Debian 12 VPS running 3x-ui and Nginx. These are the initial supported distributions; support is not tied to a VPS provider. The installer must adapt to the host instead of assuming fixed ports, paths, domains, or Nginx layouts. It must not disturb existing 3x-ui, Nginx, subscription, or firewall configuration.

The installer downloads this project from GitHub, creates an isolated Python environment, configures systemd, integrates the existing Nginx instance, provisions HTTPS, and prints the final browser URL. It may offer to install the Nginx package when absent, but it must never uninstall, purge, disable package ownership of, or otherwise remove Nginx. It must not install Caddy or Docker.

Production deployment is a separate, explicitly approved action. Development and tests must not modify the production VPS.

## Bootstrap without a repository checkout

The repository root contains `install.sh` for starting the interactive installer directly on a supported VPS:

```bash
curl -fsSL https://raw.githubusercontent.com/lavrenovalexsandr-cmyk/mihomo_sub_generator/main/install.sh | sudo bash
```

The bootstrap requires root, `curl`, `tar`, and Python 3.11 or newer. It resolves the selected ref (default: `main`) through the GitHub API, validates the returned commit SHA, downloads the archive for that exact commit, checks the archive paths and required project files, and runs `python3 -m scripts.installer.core --apply --source-dir <temporary-source>`. It does not require Git and removes the temporary checkout on exit. Set the `INSTALL_REF` environment variable when intentionally testing another branch or tag.

The bootstrap does not perform deployment itself or skip any checks. The existing core installer remains responsible for the interactive confirmation, supported OS/release and architecture checks, and all host changes.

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

The apply mode first displays an interactive menu with **Install** and **Remove**. Install asks for explicit confirmation, refreshes APT indexes and installs `python3-venv`, then prompts for the administrative username, password (without terminal echo), and public access target: public IPv4 address or DNS domain. Remove requires the operator to type `REMOVE` before proceeding. Domain names are normalized to ASCII IDNA form and must resolve in DNS before deployment continues. The password is never accepted as a command-line argument.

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

After the local health check, the installer asks whether to configure a dedicated Nginx HTTPS virtual host automatically, skip web-server configuration, or cancel the installation. Skipping leaves the application service running on loopback only; the installer prints ready-to-paste Nginx locations for an existing HTTPS server block. If automatic HTTPS/Nginx setup fails, the operator can keep the application installed without public access or cancel the installation. The failure path rolls back the generator-owned Nginx setup and stops/disables Nginx only when its package was newly installed by this attempt.

When automatic setup is selected, the core stage invokes `scripts/installer/nginx_ip.py` for IP mode or `scripts/installer/nginx_domain.py` for domain mode. Both paths use the shared certificate selector in `scripts/installer/certificates.py`: it searches system Certbot lineages for valid certificates matching the requested IP/domain, and offers Let's Encrypt or a user-supplied full-chain certificate and unencrypted private key. Every reused or supplied pair is checked for expiry, the requested SAN (including a matching single-label wildcard for domains), and certificate/private-key correspondence. Only certificates issued by this installer receive its dedicated daily renewal timer; reused certificates remain with their existing renewal owner, and custom certificates must be renewed by the operator. Re-running the initial apply is refused rather than treated as an update; an explicit update workflow will be implemented separately and must preserve state.

### Complete removal

The **Remove** operation is deliberately all-or-nothing; it does not offer selective cleanup options. After the explicit `REMOVE` confirmation, it:

- stops and disables the application service and the dedicated Certbot renewal timer/service;
- removes the application code and its virtual environment from `/opt/mihomo-sub-generator`;
- deletes the SQLite database, generated output and other mutable application data under `/var/lib/mihomo-sub-generator`;
- deletes protected application configuration, credentials, secrets and the dedicated Certbot account/certificate store under `/etc/mihomo-sub-generator`;
- deletes the dedicated ACME webroot, Certbot work/log directories, renewal units, deploy hook and only the Nginx vhost files owned by this application;
- removes the dedicated system account and group when possible.

The installer never disables, replaces, restores, or otherwise touches the stock Nginx default-site symlink. Removal deletes only the dedicated Nginx config path recorded in installer state and positively verified as generator-owned.

The removal does **not** uninstall the Nginx package, Python/system packages, alter firewall rules, touch unrelated Nginx sites, or revoke certificates at Let's Encrypt. Only the generator-owned Certbot store and its locally issued certificates/private keys are deleted. Reused certificates in the host-wide Certbot store and user-supplied certificate/key files are never deleted or modified; their renewal and revocation remain the operator's responsibility.

The generated service environment contains credentials and secrets. Do not copy it into tickets, chat, shell output, or backups without the separate backup encryption design.

## Public access

The installer accepts either a public IPv4 address or a DNS domain for the administrative UI. The UI host and the 3x-ui standard subscription host are separate integration targets: the subscription integration must derive the latter from the effective `subURI` (or its fallback) rather than assuming it matches the UI host. Both modes use:

- Nginx as the public reverse proxy.
- HTTPS on public TCP port 443.
- A random private application port on loopback.
- A separately generated random web-interface path. The path is persisted and remains unchanged across updates.
- No direct firewall exposure of the application port.

The random web UI path is not a substitute for authentication. The administrative login remains mandatory.

The generator UI path, public Mihomo subscription handling, 3x-ui standard `subPath`, and 3x-ui personal `subClashPath` are distinct concepts. Never rewrite or randomize the panel's existing subscription paths.

### IP-mode TLS implementation and constraints

Let's Encrypt issues IP-address certificates using the `shortlived` profile. They are valid for 160 hours. Certbot 5.4+ supports IP identifiers through the webroot authenticator; the Nginx installer plugin does not install these certificates automatically. The installer therefore uses a dedicated Certbot virtual environment and configures Nginx explicitly.

An IP literal cannot be used as a TLS SNI name. A client connecting to `https://<IP>/` receives the certificate configured by the IPv4 default TLS server. Replacing that default certificate can break existing no-SNI clients or services.

The IP-mode implementation is deliberately conservative because IP-literal HTTPS clients do not send a usable SNI name:
- IP mode accepts public global IPv4 addresses only.
- If Nginx is absent, the installer asks before installing the distro `nginx` package.
- It inspects the fully expanded `nginx -T` output. The expected `conf.d` include must exist, the dedicated generator config path must be unused, and there must be no existing HTTPS listener or exact `server_name` conflict for the requested IP.
- Unrelated HTTP-only virtual hosts are allowed. They are not edited, disabled, or reordered. If an HTTPS listener already exists, IP mode stops before changing Nginx because installing an IP certificate as the no-SNI default would affect that existing TLS infrastructure.
- It creates only `/etc/nginx/conf.d/mihomo-sub-generator-ip.conf`. The HTTP server matches the requested IP without claiming the HTTP default server. The HTTPS server uses the IPv4 TLS default only after proving that no HTTPS listener already exists; the existing stock HTTP default-site symlink remains untouched.
- When Let's Encrypt is selected, it stores Certbot's account, renewal configuration, and newly issued certificate material in the app-specific `/etc/mihomo-sub-generator/letsencrypt` directory. Its work files and logs are isolated under `/var/lib/mihomo-sub-generator`, while the Nginx-readable HTTP-01 webroot is isolated at `/var/lib/mihomo-sub-generator-acme`; this dedicated renewal job never runs `certbot renew` against the host-wide `/etc/letsencrypt` store.
- The shared certificate selector first searches system Certbot lineages for a valid certificate containing the exact IP SAN. The operator can reuse a match, choose Let's Encrypt, or supply a full-chain certificate and unencrypted private key. Supplied/reused certificates must be valid for at least another 24 hours, contain the requested SAN, and match the private key.
- Both IP and domain modes use the shared managed-config lifecycle manager. It creates or replaces only the generator-owned file, runs `nginx -t`, reloads only after successful validation, and restores the previous file if validation or reload fails. The installer records the exact config path in `/etc/mihomo-sub-generator/install.json` for later update and removal.
- On a failed setup, rollback removes only files/directories created by the generator and restores the previous Nginx active/enabled state if the installer changed it. It never removes or edits unrelated vhosts.
- The admin UI is proxied only under the persisted random UI path; the app port remains loopback-only. Nginx access logging is disabled in the managed server.
- A systemd timer checks renewal daily. Certbot's deploy hook runs `nginx -t` before reloading Nginx.
- The installer does not change UFW, nftables, iptables, or provider firewall settings. Inbound TCP 80 and 443 must be reachable for issuance and access.

Domain mode is less restrictive: it adds a dedicated `server_name` vhost in `/etc/nginx/conf.d/mihomo-sub-generator-domain.conf`, permits unrelated existing sites and TLS listeners, and refuses an existing exact hostname, an Nginx `.domain` alias, or a matching wildcard hostname. It does not edit or reuse existing vhosts. The shared certificate selector accepts exact DNS SANs and single-label wildcard SANs that cover the requested hostname. Both modes refuse an existing managed Certbot/webroot/renewal path when Let's Encrypt issuance is selected rather than overwriting it.
References:
- Let's Encrypt IP certificates: https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability
- Certbot IP issuance and webroot support: https://letsencrypt.org/2026/03/11/shorter-certs-certbot/
- Certbot release notes: https://github.com/certbot/certbot/releases
- Nginx HTTPS and default certificate selection: https://nginx.org/en/docs/http/configuring_https_servers.html
- TLS service identity and IP addresses: https://www.rfc-editor.org/rfc/rfc9525.html

## Installer questions

The interactive installer must ask for:

1. Administrative web username.
2. Administrative web password, entered without echo and never placed in shell history or command-line arguments.
3. Public global IPv4 address or a fully qualified DNS domain name.
4. Whether to configure the dedicated Nginx HTTPS virtual host automatically, skip web-server configuration and receive manual proxy instructions, or cancel. If automatic setup fails, the operator can continue without public access or cancel the installation.
5. Whether to enable 3x-ui Clash/Mihomo Auto-detect when it is found disabled. The installer must explain the setting and exact action before changing anything.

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

Nginx is a shared host service. The installer must follow these ownership rules without exception:

1. **Never uninstall, purge, or remove Nginx.** If the package is absent, offer to install the distribution package only after explicit confirmation. Application removal must never invoke APT removal/purge for Nginx or delete/disable Nginx's systemd unit.
2. **Never modify configuration that the installer does not own.** Do not edit, overwrite, move, rename, unlink, chmod, chown, enable, or disable pre-existing Nginx configuration files or symlinks. This includes the stock files and symlink under `/etc/nginx/sites-available/` and `/etc/nginx/sites-enabled/`.
3. Inspect `nginx -T`, including included files and active server blocks, to identify conflicts. Inspection must remain read-only.
4. Create one clearly marked, dedicated config file for this application in the included `conf.d` directory. Record its exact path in installer state.
5. The shared lifecycle manager may update or remove only that recorded file after verifying its location, regular-file status, and generator ownership marker. If ownership cannot be proven, stop and leave the file untouched.
6. If the dedicated path already exists and is not positively verified as generator-owned, refuse to overwrite it.
7. Never edit or reuse an existing vhost. Detect hostname/listener conflicts and stop rather than changing another site's configuration.
8. For IP mode, account for the no-SNI/default-certificate behavior. If a safe dedicated config cannot be added without affecting existing TLS, refuse IP mode.
9. Add HTTP-01 challenge handling only in the dedicated generator-owned vhost; do not alter existing redirects, locations, or ACME configuration.
10. Run `nginx -t` before reload. Reload only after successful validation.
11. Roll back only the dedicated file created or updated by this installer. If validation or reload fails, restore that file's prior content and permissions; never restore over a changed or unrelated file.
12. On install failure and application removal, leave the Nginx package, Nginx service unit, all unrelated configuration files, all existing site symlinks, and firewall rules untouched.

For IP mode, the expected `conf.d` include is verified explicitly; any unexpected layout causes a safe refusal. The stock default site and its symlink are never changed, including during rollback or application removal. For domain mode, existing server names are checked for exact and wildcard conflicts. Existing matching vhosts are not modified or reused; if the requested hostname is already configured, the installer stops and asks the operator to resolve that conflict outside this flow.

## HTTPS and certificate lifecycle

### Domain mode

- Normalize and validate the fully qualified domain name (including IDN-to-ASCII conversion) and require it to resolve in DNS.
- When Let's Encrypt is selected, add an isolated HTTP vhost for that exact hostname to serve ACME HTTP-01 challenges; for reused/custom certificates, configure the HTTP-to-HTTPS redirect without creating an ACME webroot. Unrelated Nginx vhosts remain untouched.
- Refuse to proceed if an exact hostname, `.domain` alias, or matching wildcard hostname is already configured in Nginx.
- Use the shared certificate selector to reuse a valid system Certbot certificate matching the DNS SAN, obtain a new Let's Encrypt certificate using Certbot webroot validation, or supply a full-chain certificate and unencrypted private key. Reused/supplied certificates are checked for expiry, SAN coverage (including a matching single-label wildcard), and key correspondence. During testing, `USE_LETSENCRYPT_STAGING = True` selects the untrusted staging CA for new issuance; set it to `False` only when production issuance is intentionally enabled.
- Configure a dedicated HTTPS vhost for the domain, proxy the random UI path to the loopback app, and redirect HTTP to HTTPS.
- Verify the login endpoint locally through the domain's TLS SNI. A daily renewal timer with a deploy hook is installed only for a certificate newly issued by this installer; reused certificates keep their existing renewal configuration, while custom certificates must be renewed by the operator.
- DNS resolution is checked before deployment; the ACME HTTP-01 request verifies that public DNS and inbound TCP 80 actually reach this VPS. The installer does not change firewall rules. Remove or correctly configure stale AAAA records if IPv6 does not reach this VPS.

### IP mode

- Validate a public global IPv4 address. The ACME request itself is the final reachability check; TCP 80 must be reachable from the public Internet.
- When Let's Encrypt is selected, require Certbot 5.4+; it is installed in a dedicated Python virtual environment and its version is checked before use.
- For new issuance, request the Let's Encrypt `shortlived` profile (about 160 hours).
- Configure Nginx certificate paths explicitly; do not assume Certbot's Nginx installer plugin supports IP certificates.
- For a certificate newly issued by this installer, install a daily renewal timer and deploy hook that runs `nginx -t` before reload. Reused certificates retain their existing renewal owner; custom certificates must be renewed by the operator.
- If port 80 / HTTP-01 is unavailable and no supported challenge method is configured, stop instead of weakening TLS or opening unexpected ports.

Certificate renewal must be monitored and visible from the management CLI.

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
- ACME account and certificate material.

An update must not re-run first-install prompts, rotate secrets, choose a new port/path, overwrite user templates, or reset the database.

Use atomic file replacement, restrictive permissions, and a rollback path. Back up state before schema migrations or destructive operations.

## Management CLI

Install a command named `mihomo-sub-generator`. It must be runnable at any time and provide an interactive menu similar in usability to 3x-ui:

1. Installation information: version, service state, internal port, public URL/path, access mode, certificate expiry/renewal status.
2. Application management: start, stop, restart, status, recent logs, update.
3. Access settings: change web credentials, internal port, UI path, domain/IP mode, check/renew certificate.
4. 3x-ui integration: connection check, subscription setting inspection, Auto-detect state, guided opt-in to enable it.
5. Backup and restore: configuration, database, templates, and required encryption material; warn that losing the encryption key makes the stored API token unreadable.
14. Uninstall: offer the same complete, all-or-nothing removal as the installer; list the exact targets and require explicit typed confirmation.
14. Exit.

The CLI must not expose secrets in normal status output. Logs must be redacted. Updates preserve persistent data. Uninstall uses the explicitly confirmed, complete removal described above and does not offer selective cleanup.

## Supported operating systems and package handling

Initial supported targets:

| Distribution | Release | Architectures | Package manager |
|---|---|---|---|
| Ubuntu Server | 24.04 LTS | amd64, arm64 | APT |
| Debian | 12 (Bookworm) | amd64, arm64 | APT |

Do not infer support for other Debian/Ubuntu releases or derivatives from a matching package manager. Check `/etc/os-release`, architecture, systemd, and required package capabilities before making changes. Keep distribution-specific package names and version constraints in a small compatibility layer rather than scattering OS checks throughout the installer.

Python dependencies must be installed in the application's isolated virtual environment; do not modify the system Python environment or rely on PEP 668 overrides. ACME tooling must be checked for the required feature set and version on each distribution. In particular, IP-certificate issuance needs a verified client that supports IP SANs and the Let's Encrypt short-lived profile; an older distribution package must not be assumed sufficient. Nginx paths and service behavior must be discovered from the running system rather than hard-coded by distribution.

## Safe execution and rollback

- Require root for installation and system-level management actions.
- Support a preflight/check mode that makes no changes.
- Detect the distribution from `/etc/os-release` and the architecture. Initially support Ubuntu Server 24.04 LTS and Debian 12 (Bookworm), on amd64 and arm64. Use APT on both distributions, but do not assume identical package versions, package availability, default paths, service defaults, Python versions, or Certbot versions. Select compatible dependencies and ACME tooling per distribution. Unsupported releases, derivatives, architectures, or init systems must be rejected with a clear message rather than partially modified.
- Check required tools, package manager, Nginx, systemd, ports 80/443, DNS/IP routing, disk space, and existing paths before mutation.
- Make changes in small stages and maintain a transaction log of files/services touched.
- Back up application state before changes. For an update, preserve the previous content and permissions of the single generator-owned Nginx config file; never copy, rewrite, or restore unrelated Nginx configuration.
- Validate generated environment, systemd unit, Nginx configuration, TLS certificate, and health endpoint before reporting success.
- Roll back only changes made by this installer; never restore over unrelated concurrent administrator changes without detecting the conflict.
- Do not automatically modify UFW/iptables/nftables. Report the required inbound ports (80 for HTTP-01 and 443 for HTTPS) and let the VPS administrator manage firewall/provider rules.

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

On minimal Ubuntu 24.04 / Debian 12 images without venv support, install the OS prerequisite once:

```bash
sudo apt-get update
sudo apt-get install -y python3-venv
```

Then rerun the test helper. The production installer separately installs `python3-venv` for the application runtime; it does not install pytest or development dependencies on the VPS.

## Development milestones

1. **Specification and safe bootstrap** — this document, repository layout, Ubuntu/Debian preflight checks, installation state model, and tests.
2. **Core installation** — dedicated user, Python venv, persistent directories, environment/secrets, systemd service, random loopback port and UI path.
3. **Nginx and TLS** — configuration discovery, managed integration, domain/IP certificate flows, validation, rollback, renewal hooks.
4. **Public Mihomo delivery** — Sub ID resolver, unauthenticated YAML endpoint, UA routing, strict non-interception of all other formats.
5. **Management CLI** — status, lifecycle, logs, update, access, panel checks, backup/restore, uninstall.
14. **Integration testing and deployment guide** — clean Ubuntu 24.04 and Debian 12 VM tests, pre-existing Nginx/3x-ui tests on both distributions, IPv4/IPv6 cases, renewal tests, rollback tests, manual production approval. The current IP TLS code still requires clean-host runtime testing before it should be used beyond the disposable test VPS.

No production VPS changes are part of repository development.
