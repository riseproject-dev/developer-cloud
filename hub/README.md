# RISE Board Farm Hub

Lightweight, real-time dashboard and telemetry aggregator for the OSU OSL RISC-V A210 board farm, bridging **Labgrid** hardware reservations and **Kubernetes** worker node telemetry.

---

## Features
- **Real-Time Labgrid Coordination**: Tracks coordinator places (`a210-board-01` .. `05`) on port `20408` (Idle, Acquired, Reserved, Offline).
- **Live Hardware Telemetry**: Non-destructive background polling of CPU load (1m/5m/15m), RAM utilization, eMMC storage, and uptime across all 5 physical boards.
- **Kubernetes Node Visibility**: Highlights cluster workers (e.g. `a210-board-05`) with live node condition, Flannel VXLAN overlay subnet (`10.244.29.0/32`), and Device Plugin status.
- **Reactive Frontend**: Single-page Vue 3 + Tailwind CSS dark dashboard receiving real-time Server-Sent Events (SSE).
- **Observability**: Exposes standard `/metrics` Prometheus format for Grafana ingestion.
- **Zero Heavy Dependencies**: Built with Python (FastAPI) and embedded SQLite in WAL mode (`hub.db`).

---

## Directory Layout
```text
hub/
├── README.md               # Documentation
├── requirements.txt        # Python package dependencies
├── deploy.sh               # One-click remote deployment to controller host
├── hub.py                  # CLI runner and entrypoint
├── app/
│   ├── config.py           # Cluster configuration & board metadata
│   ├── db.py               # SQLite WAL database models & CRUD
│   ├── coordinator.py      # Labgrid coordinator sync worker
│   ├── telemetry.py        # Hardware & Kubernetes telemetry poller
│   └── main.py             # FastAPI REST, SSE stream, and metrics endpoints
└── static/
    └── index.html          # Vue 3 / Tailwind CSS responsive web dashboard
```

---

## Quick Start & Local Execution
```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run single polling pass
python3 hub.py poll

# 3. Start web server on port 8080
python3 hub.py run --port 8080
```

---

## Remote Deployment to Labgrid Controller (`/opt/board-farm-hub`)

The Hub runs in `/opt/board-farm-hub` on `labgrid.bak.milne.osuosl.org` (`10.6.4.11`), managed by `board-farm-hub.service` and shared across the `rise` group.

### Option A: Automated Deployment (No `git clone` required on controller)
From a workstation with `ssh-osu.sh` configured, run:
```bash
./deploy.sh
```
This archives `hub/` via `tar` over SSH directly into `/opt/board-farm-hub`, creates `/opt/board-farm-hub/venv`, installs `requirements.txt`, and configures/restarts `/etc/systemd/system/board-farm-hub.service`.

### Option B: Manual `scp` or `git clone` on the Controller
If deploying directly on the controller (`10.6.4.11`):
```bash
# 1. Copy or clone files into /opt/board-farm-hub
sudo mkdir -p /opt/board-farm-hub
sudo chown -R "$USER:rise" /opt/board-farm-hub
cp -r hub/* /opt/board-farm-hub/

# 2. Create virtualenv and install dependencies
python3 -m venv /opt/board-farm-hub/venv
/opt/board-farm-hub/venv/bin/pip install --upgrade pip
/opt/board-farm-hub/venv/bin/pip install -r /opt/board-farm-hub/requirements.txt

# 3. Enable and start systemd service
sudo systemctl daemon-reload
sudo systemctl enable --now board-farm-hub.service
```

---

## Boards Being Assembled: Manual Checks and the Watch List

A shelf is assembled and tested at the office before it moves to the data center. During that time its boards go on and off, and Labgrid may not list them yet. Three commands let an operator manage that work on the public page without changing Labgrid or the Hub's settings. Run them on the Labgrid controller as the Hub service account (for example, `rise-dashboard`; never as root):

```bash
cd /opt/board-farm-hub

# Log in to each board once over SSH and record the result (passed or failed).
sudo -u <hub-account> python3 hub.py check s1-b01 s1-b02
sudo -u <hub-account> python3 hub.py check s1-b{01..10}   # bash shorthand for ten boards

# Have the running Hub poll boards every 30 seconds, until you take them off.
sudo -u <hub-account> python3 hub.py watch add s1-b{01..10}
sudo -u <hub-account> python3 hub.py watch list
sudo -u <hub-account> python3 hub.py watch remove s1-b{01..10}

# Hide unlisted boards from the public page while keeping their history
# (for example, when a shelf leaves the office for the data center).
sudo -u <hub-account> python3 hub.py remove s1-b{01..10}
```

- `check` exits with status 1 if any board failed. Each board keeps a record: first and last check, last result, and how many checks passed. A failed check is recorded too. The page shows the record as "Checked · passed" or "Checked · failed"; such a board has no live status because the Hub does not poll it (and it is excluded from `/api/v1/health` totals and live `/metrics` gauges).
- `watch` gives a board a live status like a bench board. A board stays on the list until someone removes it; `watch list` shows which boards have stopped answering. `watch remove` stops polling while keeping the board visible with its record.
- `remove` marks unlisted boards (not currently listed by Labgrid or in config) as removed so they disappear from the public page without deleting their history, also removing them from the watch list if present. Boards still listed by Labgrid are refused (exit status 1).
- `s1-b3`, `s1-b03` and `a210-s1-b03` name the same board. The Hub stores it as `<family>-s<shelf>-b<slot>`, the name its Labgrid place is expected to get, so the board shows up once when Labgrid lists it later. Any other name is refused unless the Hub already knows the board.
- When run with `sudo -u <hub-account>`, `check` uses the Hub service account's SSH key (the same key the service uses to poll watched boards), while `watch add` records the calling operator from `SUDO_USER`.
- These commands only touch the Hub's database. The running Hub publishes changes with its next push (within 30 seconds). They need no relay token and only Python's standard library.

### Settings

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `HUB_SITE` | `osu-osl` | Hosting site this Hub reports for |
| `HUB_AREA` | `office` | Where at the site this Hub runs, for example `office-lab` (rendered as "Office lab") or `data-center` ("Data center"). The default stays `office` so `HUB_ID` matches the live relay's `LEGACY_HUB_ID` (`osu-osl-office`); if you set `HUB_AREA=office-lab` on the existing office host, also pin `HUB_ID=osu-osl-office` or update the relay's `LEGACY_HUB_ID` / `PUSH_TOKEN_*` together |
| `HUB_ID` | `<site>-<area>` | The ID this Hub pushes under on the remote relay. Every Hub needs its own, and the relay needs a token for it (see [`gas/README.md`](gas/README.md)) |
| `HUB_DEFAULT_FAMILY` | `a210` | Board family added to a short name such as `s1-b03` |
| `HUB_BOARD_HOST_TEMPLATE` | `{shelf}-b{slot}` | Host name of a shelf board (`{family}`, `{shelf}`, `{slot}`) |
| `HUB_BOARD_DOMAIN` | this machine's DNS domain | Domain added to that host name |

A Labgrid place can override where a board is and its stage with the tags `site=`, `area=` and `stage=` (`bringup`, `service` or `retired`). `lfx_riscv_board_available` and `board_farm_node_ready` only include boards in the `service` stage so bring-up shelves do not drag down availability.

### Access to the database

Run `check`, `watch`, and `remove` as the Hub service account (`sudo -u <hub-account> python3 hub.py ...`) so `hub.db` and its SQLite `-wal`/`-shm` files stay owned by that account. If operators instead run the commands directly, their account must be in the group that owns `/opt/board-farm-hub` (`rise`) with the setgid bit (`chmod g+s`) on the folder. Do not run the commands as root: plain `sudo` is refused so root-owned files cannot block the Hub service from writing.

### Tests

```bash
cd hub && python3 -m unittest discover -s tests -t .
```

---

## API Endpoints
- `GET /`: Responsive web dashboard
- `GET /api/v1/health`: Controller and tracked boards health status
- `GET /api/v1/boards`: JSON list of all boards with hardware tags, telemetry, and K8s status
- `GET /api/v1/events`: Recent cluster activity event log
- `GET /api/v1/stream`: Server-Sent Events (SSE) live updates stream
- `POST /api/v1/refresh`: Trigger an immediate on-demand polling cycle
- `GET /metrics`: Prometheus formatted metrics export (including Linux Foundation LFX telemetry schemas)

---

## Linux Foundation (LFX) Telemetry Schema

The `/metrics` endpoint exports metrics conforming to the Linux Foundation LFX hardware testbed specification for the All Things Open (ATO) showcase:

| Metric Name | Type | Labels | Description |
| :--- | :--- | :--- | :--- |
| `lfx_riscv_board_available` | Gauge | `board_id`, `soc`, `location`, `k8s_joined` | Availability status of RISC-V physical boards (1=Ready, 0=Unavailable) |
| `lfx_riscv_active_jobs` | Gauge | `board_id`, `suite`, `runner_type` | Currently active CI test executions dispatched to baremetal boards |
| `board_farm_node_ready` | Gauge | `node`, `soc`, `location` | Node readiness status across testbed |
| `board_farm_temperature_celsius` | Gauge | `board` | Operating temperature in Celsius |
| `board_farm_job_duration_seconds` | Counter | `board` | Cumulative test job run duration |

