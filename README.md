# Mihomo Subscription Generator

A lightweight self-hosted service that generates personalized Mihomo (Clash) YAML configurations using read-only data from one or more 3x-ui panels and YAML templates stored on the VPS.

The service complements 3x-ui. It does not replace the panel's subscription system or manage panel clients.

## Project goals

1. Connect to a 3x-ui panel through its API.
2. Download YAML templates from user-supplied URLs and store them on the VPS.
3. Generate a personalized Mihomo YAML by combining:
   - the selected stored template (rules, groups, DNS, TUN, sniffer and other user-defined settings);
   - connection parameters belonging to the selected client, read from the connected 3x-ui panel.
4. Let the administrator generate, download, and share the resulting configuration.
5. Keep the implementation focused and small; avoid the user/client provisioning and management features of larger subscription platforms.

## Planned UI and workflow

### Settings

- **Panel connections** — add and configure 3x-ui API connections, following the general usability of the 3x-ui Nodes configuration experience. Store credentials securely.
- **Templates** — add a template by URL, download it to the VPS, retain it as an available template, and allow choosing among previously downloaded templates.

### Generate a subscription

1. Select a previously downloaded template.
2. Select a user/client from a connected 3x-ui panel.
3. Click **Generate**.
4. Download the generated YAML.
5. Copy a stable personal subscription URL.

The generated configuration must contain only the selected user's eligible connection(s), not other users' proxies.

## 3x-ui integration: read-only

3x-ui remains the source of truth for clients and connection settings.

- Read the panel data required to identify clients and build Mihomo proxy entries.
- Do not create, edit, enable/disable, suspend, or delete panel clients.
- Do not change inbounds or panel settings.
- Do not call 3x-ui mutation endpoints.
- Handle multiple inbounds and client identities carefully; do not assume that email alone uniquely identifies a client.
- Never expose UUIDs, API credentials, private keys, or other secrets in public subscription URLs or logs.

## Template handling

- Templates are downloaded from explicitly configured URLs and stored locally on the VPS.
- The administrator can select any previously downloaded template when generating a configuration.
- Preserve the template's user-authored rules, rule providers, proxy groups, DNS, TUN, sniffer, and other settings unless a specific field must be populated or adjusted for valid generated output.
- Generated proxy entries must be personalized to the selected panel client.
- Do not silently fall back to an empty configuration, DIRECT, or another user's proxies if panel data or generation fails.

## Subscription delivery and compatibility

Existing 3x-ui subscription behavior must remain intact:

- Standard subscription URL continues to serve the normal 3x-ui response for ordinary clients.
- Existing explicit JSON and Clash/Mihomo URLs continue to work.
- 3x-ui's **Auto-detect Clash/Mihomo clients** behavior is to be preserved: recognized Clash/Mihomo clients requesting the standard subscription URL should receive the generated personalized Mihomo YAML; browsers and other clients should continue receiving the formats they currently receive.
- Integrate the generator with the existing subscription endpoint using a reverse proxy (Nginx or Caddy), routing only the appropriate requests to the generator. The exact routing mechanism must be designed and tested before deployment.
- The generator's personal URL must be opaque and unguessable. Do not put panel UUIDs, emails, or API credentials in the URL.
- Do not break or replace existing subscription paths.

## Scope exclusions

The project is not intended to become a replacement for 3x-ui or a full user-management platform.

Out of scope:
- creating or deleting clients;
- changing UUIDs, passwords, flows, or inbound settings;
- provisioning, suspension, traffic/device limits, or billing;
- managing 3x-ui users from this service;
- a complex administration panel or unrelated proxy-management features.

## Security and reliability requirements

- Protect panel API credentials and stored personal subscription tokens.
- Use HTTPS at the public reverse-proxy boundary.
- Restrict administrative settings and generation actions to authorized administrators.
- Apply request timeouts and validate downloaded templates.
- Do not log credentials, UUIDs, private keys, or full generated subscription contents.
- On panel/API or rendering errors, return a clear error and never publish a partial or unsafe YAML.
- Keep generated subscriptions isolated per client.
- Test supported 3x-ui response formats and VLESS/Reality/transport variants using fixtures before connecting to production.

## Architecture direction

Initial logical components:

1. **Panel adapter** — read-only 3x-ui API client and response decoder.
2. **Template manager** — downloads, validates, stores, and lists templates.
3. **Client resolver** — maps a selected panel client to the exact inbound/client connection records.
4. **Mihomo renderer** — converts supported 3x-ui connection settings into Mihomo proxy entries and merges them into the selected YAML template.
5. **Subscription handler** — serves a generated YAML using an opaque personal URL.
6. **Admin UI** — manages panel connections and templates, and provides the generation workflow.

Implementation language, framework, storage format, and deployment packaging are intentionally not fixed yet.

## Deployment principle

Develop and test locally or in an isolated environment first. Do not install, modify, or route production VPS traffic to the generator until the behavior, security, and compatibility tests pass and deployment is explicitly approved.
