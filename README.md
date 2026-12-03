# Mihomo Subscription Generator

Self-hosted web application for generating personalized Mihomo YAML files from a fixed user template and read-only data from a 3x-ui panel.

## Core principle

The YAML template is the source of truth for the configuration. The generator does not parse, rebuild, normalize, optimize, merge, or otherwise restructure YAML.

It knows an explicit whitelist of substitution markers and replaces only those markers with values obtained from the 3x-ui API or entered in the web interface. Everything else in the template must remain byte-for-byte unchanged.

The current template is `templates/by_Lavrenov.yaml`.

### Allowed markers

| Marker | Value source |
| --- | --- |
| `__CLIENT_SUBSCRIPTION_URL__` | Selected client's subscription URL, resolved from 3x-ui settings and `subId` (or supplied manually where supported) |
| `__SUBSCRIPTION_UPDATE_INTERVAL__` | User-selected value in the web interface |
| `__DERIVED_PROVIDER_NAME__` | Derived deterministically from the full subscription URL |

Provider name derivation: lowercase URL hostname, replace dots with hyphens, then append a short stable hash of the full URL. The same URL always produces the same name; different URLs on the same host remain distinct.

No other substitutions are allowed. Unknown or unresolved markers must cause generation to fail.

## MVP workflow

1. Configure the 3x-ui panel connection: panel base URL, API path, and credentials.
2. Connect to the panel and retrieve its client list through read-only API requests.
3. Select a client.
4. Choose the subscription update interval in the web interface.
5. Read `templates/by_Lavrenov.yaml` and replace exactly the three allowed markers.
6. Download the generated YAML file in the browser.

The application must not call 3x-ui mutation endpoints or modify panel state.

## Technology

- Python
- FastAPI
- Server-rendered HTML; no separate frontend framework
- SQLite for application settings and metadata
- HTTPX for 3x-ui API requests

Dependencies should remain small and explicit.

## Security and reliability

- The panel API integration is GET-only after authentication.
- Never log credentials, subscription IDs, full subscription URLs, or generated YAML contents.
- Protect the administrative interface.
- Keep secrets out of source control.
- Use request timeouts and show clear errors without exposing sensitive response data.
- Do not publish partial output if a marker is missing or unknown.
- Keep the SQLite database and secret material outside the public/static directory, with restrictive filesystem permissions.
- Use HTTPS at the public reverse-proxy boundary when deployed.

## Explicitly out of scope for the MVP

- Creating or modifying proxy entries.
- Parsing client protocol settings or constructing Mihomo proxies.
- Parsing or restructuring YAML.
- Editing routing, DNS, TUN, Sniffer, proxy groups, rule-providers, rules, or their order.
- Public personal subscription URLs or automatic subscription refresh.
- Nginx/Caddy integration and production deployment.
- Multiple-template management or downloading templates from arbitrary URLs.
- Any 3x-ui mutation operation.

## Development and deployment

Develop and test locally or in an isolated environment first. Do not install the application on the production VPS, change its reverse proxy, or route production traffic until local tests pass and deployment is explicitly approved.

## Project status

The initial implementation is being developed on the `feature/web-mvp` branch. Issue #2 tracks the anonymized template and marker validation; it remains open until the template and tests are verified.
