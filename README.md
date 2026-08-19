# teslamate-fleet-proxy

Keep **TeslaMate v4.x** alive after Tesla's Fleet API cutover (mid-June 2026,
when a lot of us woke up to `Logging stopped` and endless 401s), **without
patching TeslaMate itself**.

Three small pieces, each fixing one specific breakage:

| Piece | Fixes |
|-------|-------|
| `auth_proxy.py` | TeslaMate's built-in token refresh sends `client_id="ownerapi"`, which Fleet API accounts reject. The proxy rewrites `client_id` to your own Fleet API app id and forwards to `auth.tesla.com`. |
| `refresh_token.sh` | Belt-and-braces token rotation: refreshes tokens yourself every 6h and injects them directly into TeslaMate's encrypted token store, then restarts the container. Survives container-boot races (retries inject once). |
| `wss_proxy.py` | TeslaMate v4.0.1 crash-loops when the streaming websocket drops. The proxy holds the client side open, reconnects upstream with backoff, and replays the last `subscribe`. |

Tested on a Raspberry Pi 4 with TeslaMate v4.0.1 (docker-compose), one car,
running as two tiny Python processes + one cron job. No extra containers.

## Prerequisites

- A Tesla **Fleet API developer account** with your own `client_id`
  (developer.tesla.com — this is the part nobody can ship for you; Tesla
  requires every user to register their own app and billing).
- An initial OAuth **refresh token** for your account/app.
- TeslaMate v4.x via docker-compose.
- Python 3.9+ with `websockets` (`pip install websockets`) for `wss_proxy.py`.

## Setup

### 1. docker-compose.yml (TeslaMate service environment)

```yaml
environment:
  - TESLA_API_HOST=https://fleet-api.prd.na.vn.cloud.tesla.com  # or .eu.
  - TESLA_AUTH_HOST=http://<proxy-host>:8765
  - TESLA_AUTH_PATH=/oauth2/v3
  - TESLA_AUTH_CLIENT_ID=<your-fleet-api-client-id>
  - TESLA_WSS_HOST=ws://<proxy-host>:4443
  - TESLA_WSS_TLS_ACCEPT_INVALID_CERTS=true
  - TESLA_WSS_USE_VIN=true
```

`<proxy-host>` is wherever you run the two proxies (same Pi is fine; use the
host's LAN IP, not `localhost`, since TeslaMate resolves it from inside the
container).

### 2. Auth proxy

```bash
TESLA_CLIENT_ID=<your-client-id> python3 auth_proxy.py
```

### 3. WSS proxy

```bash
python3 wss_proxy.py
# default upstream is the MyTeslaMate community streaming relay
# (wss://streaming.myteslamate.com/streaming/); override with WSS_UPSTREAM_URL
```

Systemd units for both are in `systemd/` — edit paths, then:

```bash
sudo cp systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now auth-proxy wss-proxy
```

### 4. Token refresh cron

```bash
echo -n '<initial-refresh-token>' > /path/to/teslamate/.refresh_token
chmod 600 /path/to/teslamate/.refresh_token
crontab -e
```

```cron
# every 6h (Tesla access tokens live 8h)
0 */6 * * * TESLA_CLIENT_ID=<id> TESLAMATE_DIR=/path/to/teslamate /path/to/refresh_token.sh
```

**If you stop/start the TeslaMate container on a schedule** (e.g. to save on
per-request billing), also run the refresh ~5 minutes after each scheduled
start. A refresh that fires in the same minute as container boot can fail to
inject and TeslaMate will run all day on stale tokens:

```cron
0 6 * * 5  cd /path/to/teslamate && docker compose start teslamate
5 6 * * 5  TESLA_CLIENT_ID=<id> TESLAMATE_DIR=/path/to/teslamate /path/to/refresh_token.sh
```

## What you end up with

- Polling works against Fleet API (billed per request — watch your quota).
- Streaming drive detection works and, going through the legacy-style
  streaming relay, has not shown up as billable "Streaming Signals" on our
  Fleet API usage dashboard so far. No promises — Tesla moves the goalposts;
  check your own billing page.
- No crash loops when streaming drops.

## What this is not

- Not a fork of TeslaMate, not a patch — stock container, config only.
- Not a way around Tesla's developer registration or billing. You still
  need your own Fleet API app.
- Not battle-tested beyond a one-car home setup. Read the ~300 lines of
  code before you trust it; that's the whole point of it being small.

## Two failure modes worth knowing about

Both of these cost us days of missing trips before we found them.

**A "Running" container is not a living TeslaMate.** If you start/stop the
container on a trigger, check the web port, not just `docker inspect
.State.Running`. When the host disk filled up, TeslaMate died *inside* a
container Docker still reported as Running — so the trigger script logged
"already running, nothing to do" on every trip for a full day and never
restarted it. Probe `http://127.0.0.1:4000`, retry a couple of times so a merely
slow container isn't killed mid-drive, and treat a non-200 as dead.

**Watch the container logs, not just the database.** The disk that filled up was
not TeslaMate's: an unrelated container on the same host had grown a 12 GB
`*-json.log` (a chatty integration retrying forever). Docker does not rotate
json-file logs by default. Either set `max-size`/`max-file` in
`/etc/docker/daemon.json` (needs a dockerd restart — every container bounces) or
run an hourly `truncate -s 0` over any `*-json.log` above a few hundred MB,
which needs no restart at all.

## Mac logbook jobs

The Google Sheet trip sync and monthly Business/Personal summary run without
OpenClaw or an AI agent. The recoverable monthly LaunchAgent template is at
`launchd/com.ark.teslamate-monthly-summary.plist`; install it to
`~/Library/LaunchAgents/`, then bootstrap it in the current GUI domain. It runs
on the first day of each month at 02:15 and calls
`workspace-main/scripts/teslamate_monthly_summary.py`, which first runs the
normal trip sync and then idempotently updates the previous month's row.

The trip sync refuses to fold unrecorded kilometres into a trip: if the odometer
jumps more than 0.5 km between one drive's end and the next drive's start, that
gap is written to a local ledger (`logs/teslamate-gaps.json`) and pushed to
Telegram, and the sync carries on with the following drives. It used to raise
instead — one 22.7 km gap froze the sheet for five days while the traceback sat
in a log file nobody was reading. Run it with `--dry-run` to see what it would
append without touching the sheet or the cursor.

## License

MIT
