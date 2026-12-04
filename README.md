# hass-shim

Add-on support for **Home Assistant Container**, by satisfying the Supervisor API
that the `hassio` integration expects.

> Status: phase 0 confirmed on a real install. HA 2026.11.3 loads the `hassio`
> integration against the stub with no errors, creates its config entry, and
> populates Supervisor entities. The Add-on Store panel itself is unverified —
> that needs a logged-in browser.

## The hypothesis

Home Assistant's `hassio` integration talks to Supervisor over plain HTTP with a
bearer token, and nothing else:

- `SUPERVISOR` = `host:port`, `SUPERVISOR_TOKEN` = shared secret
- `Authorization: Bearer <token>` on every request
- `{"result": "ok", "data": {...}}` for every JSON reply

If that is true, then a stub on a host named `supervisor` is enough for a
Container install to boot as *Supervised* and render an Add-on Store.

If it is false, the breakage will be immediate and specific, and that negative
result is the most valuable thing this repo can produce: it tells you how much of
Supervisor is Docker socket, OS agent and AppArmor rather than HTTP.

## Why this is plausible

`bootstrap.py` only loads the `hassio` integration when the `SUPERVISOR`
environment variable is present, and `async_setup` refuses to start without both
variables, removing any existing config entry. In a plain Container install
neither exists, so the integration never runs and the Add-on Store never appears.

Everything after that gate is HTTP. The nine calls HA makes on its first
coordinator refresh are documented in
[`docs/supervisor-api-contract.md`](docs/supervisor-api-contract.md), each with
the exact fields required by the client's own dataclasses. Three more turned up
only at runtime — `/jobs/info`, `/discovery`, `/resolution/info` — which is why
the stub logs every request it does not recognise.

The one field that decides what kind of install HA thinks it is:

```json
{"hassos": null}
```

Non-null means Home Assistant OS. Null means Supervised — OS entities and OS
device registration stay out of the UI, while the Add-on Store still appears.

## What is in the repo

| Path | Purpose |
|---|---|
| `docs/supervisor-api-contract.md` | The contract, extracted from HA 2026.11.3 and `aiohasupervisor` 0.8.1. Env trigger, wire format, startup call set, required fields, full endpoint inventory. |
| `spike/stub_supervisor.py` | Phase 0 stub. Standard library only. Serves the startup calls, logs every request, 401s on a bad token, 404s loudly on anything unrecognised. |
| `tools/contract.py` | Records the live contract from a running container and verifies the stub against it. |
| `tools/upstream.py` | Same comparison, but against `home-assistant/core` and its pinned client, with no HA needed. |
| `.github/workflows/upstream-contract.yml` | Daily check; files an issue when upstream moves. |
| `contract/*.json` | Recorded contracts, one per HA + `aiohasupervisor` version pair. |

## Running the stub

```sh
SUPERVISOR_TOKEN=shim-token python3 spike/stub_supervisor.py --port 8124
```

Then point Home Assistant at it, in the `homeassistant` service:

```yaml
services:
  homeassistant:
    network_mode: host          # required for mDNS and HomeKit anyway
    environment:
      TZ: America/New_York
      SUPERVISOR: 10.0.0.101:8124
      SUPERVISOR_TOKEN: shim-token
```

With host networking there is no container network to attach a `supervisor`
alias to, so address the shim by IP (or add the name to the host's `/etc/hosts`).
`SUPERVISOR` is `host:port`; the integration builds `http://{SUPERVISOR}` from it.

Restart HA and read the stub's output. What you are looking for:

- HA starts normally, on the same URL as before
- an "Add-on Store" (panel id `app`) appears in the sidebar
- the Settings pages gain Supervisor-sourced entries
- no OS or "update Home Assistant OS" affordances, because `hassos` is null

And what the log is for: every request the stub does not recognise is printed as
`!! … 404 UNIMPLEMENTED`. That list is the actual answer to "how much Supervisor
do we have to fake".

### What it looked like on a real install

Against HA 2026.11.3 on Debian 12, stub on `:8124`, `hassos: null`:

- the `hassio` config entry is created — source `system`, title "Supervisor"
- 11 entities appear: Core, Supervisor and Host CPU/memory/disk, plus two update
  entities
- no OS entities and no OS update entity, which is the point of `hassos: null`
- zero `hassio` errors in the HA log once the stub answered everything
- 15 of the client's 108 endpoints served; that is enough for boot, not enough
  for a working add-on store

## Keeping it current

The contract is a snapshot of HA 2026.11.3 and `aiohasupervisor` 0.8.1, both of
which change. After any upgrade, re-record and compare:

```sh
./tools/contract.py verify --remote blaine@10.0.0.101
```

`verify` reads the *running* container, not these docs, and checks three things:

1. **Endpoints the stub serves that the client no longer offers** — a removal or
   rename upstream. These are failures: the route is dead.
2. **Response models that changed** — a field added, removed, or moved between
   required and optional. Failures, because mashumaro will reject the payload.
3. **The stub's payloads, parsed by the live models** — the same check the
   integration performs at runtime, so a missing key is caught before HA sees it.

It exits non-zero on any failure, so it drops into CI or a post-upgrade hook.

```sh
./tools/contract.py snapshot --remote blaine@10.0.0.101   # record a new baseline
./tools/contract.py verify   --baseline contract/2026.11.3_aiohasupervisor-0.8.1.json
```

Recording a snapshot per version pair means an upgrade produces a reviewable
diff in the repo rather than a surprise in the Home Assistant log.

### Runtime is the other half

The static check covers what HA *can* call. The shim's log covers what it
*does* call, which is the part no model file can tell you:

```sh
sudo journalctl -u hass-shim --no-pager \
  | grep -oE '(GET|POST) /[a-z0-9/]*' | sort | uniq -c | sort -rn
```

Anything appearing as `!! … 404 UNIMPLEMENTED` is a real gap: HA asked for it,
and a stub that intends to stay useful has to answer it.

## Upstream checks in CI

`.github/workflows/upstream-contract.yml` runs daily at 06:17 UTC, and on demand
via `workflow_dispatch`. It needs neither Docker nor a running Home Assistant:

1. sparse, blobless clone of `home-assistant/core`
2. read `MAJOR/MINOR/PATCH` from `homeassistant/const.py`
3. read the `aiohasupervisor` pin from the `hassio` manifest
4. `pip install` exactly that version
5. compare endpoints, model fields and integration call sites against `contract/`

If something the stub depends on changed, it opens an issue titled
`upstream contract changed: HA <version>`. That means one of:

- a served endpoint is gone from the client
- a served model lost a field, or a field changed required↔optional
- the integration starts calling an endpoint the stub does not serve
- `aiohasupervisor` moves major or minor — the client is the contract, and that
  is a real boundary (0.8 → 0.11), unlike HA's version number

The issue carries the failures, the notes, a collapsed list of every client call
the stub does not serve, and the four commands that fix it. It never opens a
second issue for the same HA version.

Everything else goes to the run summary and stays there: HA version bumps, new
endpoints and models, optional fields added. Visible on every run, not turned
into a task. A separate issue (`upstream contract check failed`) is filed if the
check itself cannot run, so a broken workflow never looks like a healthy one.

Enabling it requires the workflow to be committed and pushed to the default
branch. `issues: write` is already declared; if the org restricts default
`GITHUB_TOKEN` permissions, that step needs a PAT instead.

### Running it locally

`aiohasupervisor` 0.8.x requires **Python >= 3.13**, which Debian 12 does not
ship. A managed interpreter avoids adding apt sources to a production host:

```sh
uv python install 3.13
uv venv --python 3.13 .venv
uv pip install aiohasupervisor==<the pin>
.venv/bin/python tools/upstream.py --core-dir /path/to/home-assistant/core
```

Without `--core-dir` it clones core itself into a temp directory.

## Reversing it

Delete the three config lines and restart. Nothing on the HA side is modified:
the config entry is created at runtime, and with the env vars gone the
integration removes it on the next start.

## Notes

- Version-sensitive: the contract is derived from HA 2026.11.3 and
  `aiohasupervisor` 0.8.1. Re-derive it when either changes.
- The stub validates its own payloads against `aiohasupervisor`'s models, which
  is why Python is used here despite the usual preference for perl/bash/js.
- The stub reads the whole request body on every method, including GETs. HA's
  websocket bridge sends `json={}` even for a GET, and the Supervisor client
  forwards it, so an unread body would sit in the keep-alive stream and turn the
  next request into `Unsupported method ('{}GET')`. Keeping the connection alive
  therefore means draining, not closing it. See issue #12.
- Not affiliated with or endorsed by Home Assistant, Nabu Casa, or the
  `home-assistant` GitHub organisation. "Hass" is an abbreviation; the name is
  not a claim on their branding.

## License

Apache-2.0. See [LICENSE](LICENSE).