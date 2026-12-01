# What HA's `hassio` integration actually demands

Derived by reading source, not by guessing. Everything here was extracted from a
running HA **2026.11.3** container on `mean` (2026-12-01):

| Source | Path inside the `homeassistant` container |
|---|---|
| HA integration | `/usr/src/homeassistant/homeassistant/components/hassio/` |
| API client | `/usr/local/lib/python3.14/site-packages/aiohasupervisor/` (0.8.1) |
| Payload models | `…/aiohasupervisor/models/*.py` (mashumaro dataclasses) |

Re-derive this when either version changes. The model files are the contract;
this document is a snapshot of them.

## Hypothesis

The `hassio` integration talks to Supervisor over plain HTTP with a bearer
token, and nothing else. If that is true, a stub listening on a host named
`supervisor` is enough for HA to boot as a *Supervised* install and render the
Add-on Store. If Supervisor-specific assumptions leak in (OS agent calls, Docker
socket, AppArmor, ingress proxying to containers that do not exist), the store
will be the first thing to break, and that is the result worth recording.

## The trigger: two environment variables

`homeassistant/bootstrap.py`:

```python
ENV_SUPERVISOR = "SUPERVISOR"
...
if ENV_SUPERVISOR in os.environ:
    domains.update(DEFAULT_INTEGRATIONS_SUPERVISOR)   # {"hassio"}
```

`hassio/__init__.py::async_setup`:

```python
for env in ("SUPERVISOR", "SUPERVISOR_TOKEN"):
    if os.environ.get(env):
        continue
    _LOGGER.error("Missing %s environment variable", env)
    ...  # removes the config entry, returns False
```

So:

- `SUPERVISOR` = `host:port` of the shim (the integration builds
  `http://{SUPERVISOR}` from it — see `handler.py:41`)
- `SUPERVISOR_TOKEN` = shared secret, sent as `Authorization: Bearer <token>`

Both must be set, and `SUPERVISOR` must resolve from inside HA. No env var, no
integration — HA silently behaves as a Container install, which is what it does
today.

## Wire format

`aiohasupervisor/client.py` builds `URL(api_host).joinpath(uri)` where `uri` is
relative (`"info"`, never `"/info"`). Every JSON response must be:

```json
{"result": "ok",    "data": { ... }}
{"result": "error", "message": "…", "error_key": "…", "job_id": null, "extra_fields": null}
```

Notes that matter when writing the stub:

- `Content-Type` must contain `application/json` or the client raises
  `SupervisorResponseError` even on a 200.
- Any HTTP status >= 400 raises a typed exception, mapped by status
  (400/401/403/404/503) and further refined by `error_key`.
- `data` is validated by mashumaro dataclasses. Missing required fields fail
  parsing; unknown extra fields are ignored.
- `X-Hass-Source` is sent for diagnostics (`core/aiohasupervisor`,
  `core.handler`). Echo it in logs to tell callers apart.

## Startup: the call set that must succeed

`HassioMainDataUpdateCoordinator._async_update_data` (`coordinator.py:1689`)
gathers eight calls, then one more. **Any failure raises `UpdateFailed` and the
coordinator stays broken**, so all nine must answer on the first refresh:

| # | Request | Model | Notes |
|---|---|---|---|
| 1 | `GET /info` | `RootInfo` | `hassos: null` ⇒ treated as *Supervised*, not HAOS. The single most important field in this project. |
| 2 | `GET /core/info` | `HomeAssistantInfo` | `ip_address` is a required `IPv4Address` |
| 3 | `GET /supervisor/info` | `SupervisorInfo` | `feature_flags: {}` is valid |
| 4 | `GET /os/info` | `OSInfo` | fetched even when `hassos` is null; result is discarded if not HAOS |
| 5 | `GET /host/info` | `HostInfo` | disk figures are floats (bytes) |
| 6 | `GET /store` | `StoreInfo` | `{"addons": [], "repositories": []}` is a valid empty store |
| 7 | `GET /network/info` | `NetworkInfo` | needs `interfaces` + a `docker` block |
| 8 | `GET /ingress/panels` | `IngressPanels` | `{"panels": {}}` |
| 9 | `GET /mounts` | `MountsInfo` | `{"default_backup_mount": null, "mounts": []}` |

Then, outside the coordinator:

| Request | Used by | Behaviour |
|---|---|---|
| `GET /supervisor/ping` | `system_health.py` | only HTTP 200 is checked |
| `GET /core/logs/latest?lines=5000` | `async_setup` log reader | plain text, not JSON; failure is only a debug log |
| `GET /addons` | add-on coordinator | `{"addons": []}` |

`is_hass_os = info.hassos is not None` gates the OS entity, the OS update
entity, and the OS device registration. Reporting `hassos: null` keeps every
one of those out of the UI — the correct choice for a container host.

## Required fields, verbatim

Only fields with no default in the dataclass are required. `X | None` **without**
a default still counts as required in mashumaro — send the key with `null`.

```
RootInfo          supervisor, homeassistant, hassos, docker, hostname,
                  operating_system, features, machine, machine_id, arch,
                  state, supported_arch, supported, channel, logging, timezone
HomeAssistantInfo version, version_latest, update_available, machine,
                  ip_address, arch, image, boot, port, ssl, watchdog,
                  audio_input, audio_output, backups_exclude_database,
                  duplicate_log_file
SupervisorInfo    version, version_latest, update_available, channel, arch,
                  supported, healthy, ip_address, timezone, logging, debug,
                  debug_block, diagnostics, auto_update, country,
                  detect_blocking_io, feature_flags
OSInfo            version, version_latest, version_pending, update_available,
                  board, boot, data_disk, boot_slots
HostInfo          agent_version, apparmor_version, chassis, virtualization,
                  cpe, deployment, disk_free, disk_total, disk_used,
                  disk_life_time, features, hostname, llmnr_hostname, kernel,
                  operating_system, timezone, dt_utc, dt_synchronized,
                  use_ntp, startup_time, boot_timestamp, broadcast_llmnr,
                  broadcast_mdns
NetworkInfo       interfaces, docker{interface, address, gateway, dns},
                  host_internet, supervisor_internet
IngressPanels     panels
MountsInfo        default_backup_mount, mounts
StoreInfo         addons, repositories
```

Enumerated values seen in the models: `state` in
`initialize|setup|startup|running|freeze|shutdown|stopping|close`; `channel` in
`stable|beta|dev`; `logging` in `debug|info|warning|error|critical`;
`host.features` are open strings (`disk`, `haos`, `hostname`, `journal`,
`mount`, `network`, `ntp`, `os_agent`, `reboot`, `resolved`, `services`,
`shutdown`, `timedate`) — advertise only what the shim actually serves.

## Why `hassos: null` is the lever

`hassio/__init__.py` also creates a Supervisor system user and registers the
sidebar panel unconditionally (`frontend.async_register_built_in_panel(hass,
"app")` — note the 2026.x rename from `hassio`). What `hassos: null` avoids:

- OS entity + OS update entity (`sensor.py:244`, `update.py:75`)
- OS/Disk device registration
- any UI affordance that would offer to update or reconfigure HAOS

It does **not** hide the Add-on Store. The store panel comes from the config
entry, not from `hassos`.

## Full endpoint inventory

Everything `aiohasupervisor` 0.8.1 can call. Phase 0 only needs the nine above;
this is the map for later phases, and a warning about how much Supervisor
surface area a real add-on store touches.

| Area | Endpoints |
|---|---|
| root | `GET info`, `POST reload_updates`, `POST refresh_updates`, `GET available_updates` |
| core | `GET core/info`, `GET core/stats`, `POST core/{options,update,restart,stop,start,check,rebuild}`, `GET core/logs/latest` |
| supervisor | `GET supervisor/{ping,info,stats}`, `POST supervisor/{update,reload,restart,options,repair}` |
| addons | `GET addons`, `GET addons/{slug}/info`, `GET addons/{slug}/{options/config,stats}`, `POST addons/{slug}/{uninstall,start,stop,restart,options,options/validate,rebuild,stdin,security}` |
| store | `GET store`, `GET store/{repositories,repositories/{repo}}`, `GET store/addons`, `GET store/addons/{slug}`, `GET store/addons/{slug}/{changelog,documentation,availability}`, `POST store/addons/{slug}/{install,update}`, `POST store/reload`, `POST store/repositories`, `DELETE store/repositories/{repo}`, `POST store/repositories/{repo}/repair` |
| backups | `GET backups`, `GET backups/info`, `GET backups/{id}/info`, `GET backups/{id}/download`, `POST backups/{options,reload,freeze,thaw,new/full,new/partial,new/upload}`, `POST backups/{id}/restore/{full,partial}`, `DELETE backups/{id}` |
| host | `GET host/info`, `GET host/services`, `GET host/disks/default/usage`, `POST host/{reboot,shutdown,reload,options}` |
| os | `GET os/info`, `GET os/config/swap`, `GET os/datadisk/list`, `GET os/boards/*`, `POST os/{update,config/swap,config/sync,datadisk/move,datadisk/wipe,boot-slot}` |
| network | `GET network/info`, `GET network/interface/{if}/info`, `GET network/interface/{if}/accesspoints`, `POST network/reload`, `POST network/interface/{if}/{update,vlan/{id}}` |
| mounts | `GET mounts`, `POST mounts`, `POST mounts/options`, `PUT mounts/{name}`, `DELETE mounts/{name}`, `POST mounts/{name}/reload` |
| jobs | `GET jobs/info`, `GET jobs/{id}`, `POST jobs/{options,reset}`, `DELETE jobs/{id}` |
| resolution | `GET resolution/info`, `GET resolution/issue/{id}/suggestions`, `POST resolution/{healthcheck,check/{slug}/options,check/{slug}/run}`, `POST resolution/suggestion/{id}`, `DELETE resolution/{suggestion,issue}/{id}` |
| discovery | `GET discovery`, `GET discovery/{uuid}`, `POST discovery`, `DELETE discovery/{uuid}` |
| ingress | `GET ingress/panels`, `POST ingress/{session,validate_session}` |
| time | `GET time/info`, `POST time/options` |

## Open questions for the spike

1. Does mashumaro accept a missing key for an `X | None` field with no default?
   The stub sends every key, so this only matters for hand-written payloads.
2. Does the add-on store frontend call `/store` and `/addons` at panel open, or
   only on `GET /store/repositories`? Watch the request log.
3. Does anything require the Docker socket namespace to exist on disk, or is it
   all HTTP and therefore whole-hog fakeable?
4. `ingress/panels` is fetched on every coordinator refresh — confirm an empty
   dict does not make the frontend render a broken panel.