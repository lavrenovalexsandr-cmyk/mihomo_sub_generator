[Русская версия](README.md)

# Mihomo Subscription Generator

**Quick installation on a supported VPS:**

```bash
curl -fsSL https://raw.githubusercontent.com/lavrenovalexsandr-cmyk/mihomo_sub_generator/main/install.sh | sudo bash
```

This command starts the interactive installer. Read the [installation and operations guide](docs/INSTALLER.md) before running it.

Mihomo Subscription Generator is a self-hosted web application that generates a personalized Mihomo YAML configuration from a local template and read-only client data retrieved from a 3x-ui panel API. It provides a ready-to-import configuration without rebuilding proxies or routing rules.

## Features

- Connects to 3x-ui through its API using a Bearer token; reads clients and subscription settings.
- Selects an enabled client with a `subId`, a local YAML template, and a subscription update interval.
- Generates YAML by replacing only explicitly allowed markers. The template remains the source of truth: the application does not parse or restructure YAML, proxy groups, or routing rules.
- Resolves the selected client's personal Clash/Mihomo subscription URL from 3x-ui settings.
- Provides an authenticated web interface, CSRF protection, and encryption for the stored API token.
- Includes an interactive VPS installer with full and partial reinstall/removal workflows.
- Deploys behind Nginx with HTTPS; the application listens on loopback only.

## Principles and scope

- The 3x-ui integration is read-only. The application does not create, modify, or delete panel clients, inbounds, or settings.
- YAML is not parsed, normalized, optimized, or merged. Only three explicitly allowed template markers are replaced.
- Routing, DNS, TUN, Sniffer, proxy groups, and rule providers remain under the template's control.
- The administrative interface requires login; public subscription delivery is separate from the admin interface.
- Secrets and user data are stored outside the public web root.

## Documentation

- [VPS installation, architecture, Nginx, and TLS](docs/INSTALLER.md)
- [Removal and reinstall: modes, dependencies, and preservation guarantees](docs/LIFECYCLE.md)
- [Environment variable example](.env.example)

## Supported platform

The installer targets Ubuntu Server 24.04 LTS and Debian 12 (Bookworm), on amd64 and arm64. Other distributions and releases are not currently declared supported.

## Development and tests

Python 3.11 or newer is required. Run the full test suite with:

```bash
python3 scripts/run_tests.py -q
```

The helper creates or reuses the repository-local `.venv`, installs application and development dependencies, and runs pytest without installing it into system Python.

Further development, validation, safe installation, and operational details are documented under [docs/](docs/).
