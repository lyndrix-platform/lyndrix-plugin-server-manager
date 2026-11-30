# Configuration

## Catalog source

The plugin serves exactly one catalog at a time, chosen in this order:

1. the **active release** in the platform database — stored with `POST /catalog/releases`, activated for
   every cluster instance, kept by content hash;
2. a **directory** inside the plugin root (default `catalog/`, git-ignored; another directory can be set
   under Settings and is persisted in the plugin's Vault namespace as `catalog_dir`);
3. the bundled synthetic **demo catalog** (`examples/`).

A catalog is activated as a whole. If a new state is invalid, the previous one stays active, the plugin
reports `degraded` and the diagnostics are available to administrators (`GET /catalog`).

For a cluster, use releases: a directory exists on one instance's disk only.

## Permissions

| Permission | Purpose |
|---|---|
| `api:read` / `api:write` | read / save configurations and call workflow routes |
| `server_manager:review`, `server_manager:approve`, `server_manager:order` | targets for catalog roles |
| `server_manager:ingest` | push servers as the source named like the calling account |
| `server_manager:admin` | catalog administration |

Catalog roles (`roles` section of a catalog) map to these permissions; see
[security](catalog/security.md).

## Environment

The plugin has no environment variables of its own. Database and Vault come from the platform.
Secrets are stored in the plugin's own Vault namespace via `ctx.get_secret` / `ctx.set_secret`; see
[Plugin development → state and secrets](https://docs.lyndrix.eu/plugins/).
