# RISC-V Developer Cloud: Data Center Dashboard Service Layout and Labgrid v26.1

**Status:** Draft | **Date:** 2026-12-17 | **Author:** Hai Bi | **Related:** [#8](https://github.com/riseproject-dev/developer-cloud/issues/8), [#9](https://github.com/riseproject-dev/developer-cloud/pull/9), [#10](https://github.com/riseproject-dev/developer-cloud/pull/10)

> **Terminology:** In this document, **dashboard** means the public web page, and **dashboard service** means the program that probes boards and pushes status to the relay (`hub/hub.py` today). This follows the proposed rename away from "hub" to avoid mixing the two up.

## 1. Summary & Recommendation

This document compares two layouts for running the dashboard service at the OSU-OSL **data center** (~100 Zhihe A210 boards across 10 shelves), alongside the **Labgrid v26.1** upgrade:

* **Option (a) — Centralized (recommended):** Run **one** dashboard service container on the RISE-managed GitHub Actions runner host (Tier 3).
* **Option (b) — Decentralized:** Run **one** dashboard service install on **each** of the four OSU-OSL Labgrid exporter hosts (Tier 2).

In both options, the **OSL office lab** keeps its own single dashboard service on the all-in-one Labgrid host (for bench boards and temporarily assembled shelves), and the dashboard service continues to **push** status to the relay.

**Why (a) wins now:** [Labgrid v26.1](https://github.com/labgrid-project/labgrid/releases/tag/v26.1) (released 2026-12-16) adds built-in remote ADB support (`USBADBDevice` / `ADBDriver`), which starts a per-device ADB server on acquire and runs `adb kill-server` first to clear any global ADB server. Once Android CI adopts `v26.1`, a shared always-on `adb-server.service` can no longer sit alongside Labgrid — removing the main advantage of (b) (lock-free local USB ADB) while letting (a) reach USB ADB over the network using the same short acquire flow as serial.

To keep Shelf 1 bring-up and existing bench CI untouched, this document proposes **leaving the OSL office lab host on Labgrid 26.0 for now** and targeting **Labgrid v26.1 on the new data center machines first**.

## 2. Background: Three-Tier Data Center Topology

In the OSL office lab today, one all-in-one host runs the Labgrid coordinator, the Labgrid exporter (with USB cables to the five bench boards), the GitHub Actions runners, `adb-server.service`, and `hub/hub.py`.

In the data center, those roles split across three tiers (per the agreed three-tier plan):

| Tier | Host / Role | Managed by | Connects to boards via |
| :--- | :--- | :--- | :--- |
| **Tier 1** | 1 control node (Labgrid coordinator on port `20408`, DHCP/TFTP/HTTP) | OSU-OSL (Chef) | Backend subnet |
| **Tier 2** | 4 rackable x86 Labgrid exporter hosts (up to 3 shelves each) | OSU-OSL (Chef) | USB (`<= 5 m`) to shelf USB hubs (serial consoles, USB-C ADB/DFU) |
| **Tier 3** | 1 dedicated x86 GitHub Actions runner host (32+ cores, 64 GB RAM, NVMe) | RISE | Backend subnet (to boards, Tier 1, and Tier 2) |

**Network layout:** Each shelf has an in-shelf switch connecting its 10 boards and 2 relay boards into one uplink to the site switch. In Phase 1, boards share a single backend subnet with no public addresses (per-board network isolation is deferred to Phase 2). The exporter host sits on the **USB** path, not on the boards' Ethernet path — so a central service on Tier 3 has the same IP reachability to boards as a service on Tier 2, assuming firewall rules permit it.

```text
Tier 3 (RISE)                 Tier 1 (OSU-OSL)           Tier 2 (OSU-OSL, x4)
+----------------------+      +-------------------+      +----------------------+
| GHA runners          |----->| Labgrid           |<-----| labgrid-exporter     |
| Dashboard service (a)|      | coordinator :20408|      | (ser2net, adb on     |
+----------+-----------+      +-------------------+      |  acquire)            |
           |                                             +----------+-----------+
           | SSH (and ser2net / adb ports                           | USB (<= 5 m)
           | when a board is acquired)                              v
           |                                             +----------------------+
           +------------[ shared backend subnet ]------->| Shelf boards (x10)   |
                                                         +----------------------+
```

## 3. Why Android CI Needs Remote ADB Anyway

Moving from one all-in-one host to the three-tier layout affects the **Android CI workflow** independently of where the dashboard service runs, because the GitHub runner sits on Tier 3 while the USB-C cable plugs into Tier 2:

* **Still works across hosts:** Labgrid reservation/acquire, serial console access (forwarded by `ser2net`), and `fastboot udp` flashing over Ethernet.
* **Does not work across hosts as written:**
  1. `boards/zhihe-a210/adb_driver.py` runs `adb -s <serial>` with no host flag, talking to `127.0.0.1:5037` on the runner host, while `adb-server.service` on the exporter listens only on `127.0.0.1:5037`. (The ADB smoke test `test_usb_adb_connectivity` skips itself when the ADB resource is unavailable unless `--require-adb` is passed.)
  2. `boards/zhihe-a210/pytest/conftest.py` (`_ensure_adb_authorized`) reads `adbkey.pub` from local disk (`ADB_PUBKEY_PATH`, `/var/lib/tftpboot/releases/adbkey.pub`, or `~/.android/adbkey.pub`). On split hosts, the board must trust the **exporter's** ADB public key (or a shared key deployed across Android exporters).
  3. On the office host today, `/usr/local/bin/adb` symlinks into `/var/lib/tftpboot/releases/...`, and `conftest.py` overrides `adb_driver.tool` with the `adb` bundled inside each release tarball. Across hosts, the client `adb` (Tier 3) and server `adb` (Tier 2) must match versions.
  4. `.github/workflows/aosp-zhihe-a210.yml` hardcodes `LG_COORDINATOR: "127.0.0.1:20408"` and downloads releases into `/var/lib/tftpboot/releases`.
  5. Today `adb-server.service` runs under a personal account rather than a dedicated service account.

### Ways to Solve Remote ADB

| Approach | How it works | Effect on central dashboard service | Main downside |
| :--- | :--- | :--- | :--- |
| **A. Upgrade to Labgrid v26.1** *(recommended)* | Use `USBADBDevice` / `ADBDriver`. On acquire, the exporter launches a per-device ADB server on a free port and stops it on release. | Central service can reach both serial and USB ADB through Labgrid with the same short acquire flow, and no SSH to exporters. | Requires lockstep upgrade (RPM + runner containers) and retiring `adb-server.service`. |
| **B. Stay on 26.0; SSH tunnel in `adb_driver.py`** | Keep `adb-server.service` local-only on each exporter; runner reaches port `5037` via SSH. | Central service could also poll ADB without acquiring if given SSH access to exporters. | Keeps custom `adb_driver.py` and per-exporter `adb-server.service` in Chef; likely throwaway once upgrading to `v26.1`. |
| **C. ADB over TCP (`:5555`)** | Set `persist.adb.tcp.port=5555` in Android; talk straight to `<board>:5555`. | Simplest for dashboard service (no lock; `hub/app/telemetry.py` already probes `:5555`). | As of the 2026-11-11 progress log, the Android kernel did not bring up `eth0` yet (only U-Boot used Ethernet). Does not test USB-C ADB. |

### How Labgrid v26.1's `ADBExport` Works

Per `labgrid/remote/exporter.py` and `labgrid/driver/adb.py` in `v26.1`:

1. When a place with a `USBADBDevice` is acquired, the exporter runs `adb kill-server` first so a global ADB server on port `5037` cannot hold USB devices.
2. It starts `adb server nodaemon -a -P <port> --one-device <serialno>` and advertises `host`, `port`, and `serialno` via `RemoteUSBADBDevice`.
3. On the client, `ADBDriver` connects with `adb -H <host> -P <port> -s <serialno>` (via `proxymanager.get_host_and_port`).
4. When the place is released, the exporter stops that subprocess (`SIGTERM`, then `SIGKILL` after 2 s).

Two consequences follow:

* **Retire `adb-server.service`:** Because `ADBExport` invokes `adb kill-server` on acquire, a separate persistent `adb-server.service` cannot stay running alongside `USBADBDevice` (systemd would fight it). Running `adb` under `labgrid-exporter` also moves it off a personal account and onto the `labgrid` user.
* **Security note (`-a`):** `ADBExport` binds each per-device ADB server on all interfaces (`-a`) on an ephemeral port while the board is acquired. Because ADB key authentication is between the ADB server and the board (not between the client and the ADB server), anyone who can reach that port can run ADB against that board while it is acquired. This matches `ser2net`'s trust model on the backend subnet; exporter firewalls should restrict those ports to the runner host (or use Labgrid's SSH proxy).

## 4. Labgrid 26.0 → v26.1 Compatibility Check

Checked the `v26.1` release notes and `v26.0...v26.1` diff against this repository (`e05099d`) and the OSL office lab host (`labgrid` `26.0`, AlmaLinux 10.3):

| `v26.1` change | Status in our setup | Impact |
| :--- | :--- | :--- |
| Python `>= 3.11` required | Office host runs Python `3.12.16` | OK |
| `attrs >= 22.2.0` required | Office host has `26.1.0` | OK |
| Assumes `ser2net >= 4.1.7` | Office host has `4.6.0` | OK |
| `--one-device` flag in `adb` | Host `adb` (`1.0.41` / `37.0.0`) supports `--one-device` | OK |
| `ETH008` relay driver (Shelf 1 power) | Diff from `26.0` is formatting only | No break |
| Removed `AndroidFastboot`, `NetworkAndroidFastboot`, `STATE`/`PLACE` env vars, `StepReporter`, `UBootDriver.boot_expression` | Not used (`exporter.yaml` uses `AndroidUSBFastboot`; `client-aosp.yaml` uses `AndroidNetFastboot`) | No break |
| `resources.yaml` saved only with `--debug` | Not read by `hub/` or workflows | No break |
| `--isolated` exporter flag changes host/proxy naming | Not set on the office exporter | No break now; verify if enabled in data center |
| `LG_TOKEN` renamed to `LG_RESERVATION` | Used in `conftest.py` and `kernel_test.yml` | Deprecated only; `reserve --shell` exports both during transition |
| Coordinator RPCs (`AddPlace`, `GetPlaces`, `AllowPlace`, `PollReservation`, `GetReservations`) | Marked `deprecated = true`, not removed | Still upgrade coordinator, exporters, and runners in lockstep |
| `hub/app/coordinator.py` CLI parsing (`places`, `show`) | Core `Place.show()` fields unchanged | Not expected to break; needs live test |
| Packaging changes | Replaces `pyserial-labgrid` with `pyserial >= 3.5`; bumps `protobuf >= 5.29.6` and `setuptools >= 77.0.0` (build) | RPM and runner container build only |

**Scaling improvements relevant to this proposal:** `v26.1` also removes the 500 ms wait under the global coordinator lock on every `ser2net` acquire, stops rewriting `places.yaml` when nothing changed, and requeues reservations when acquiring an allocated place fails.

Note that **upgrading to `v26.1` alone does not disturb `adb-server.service`** as long as `exporter.yaml` keeps using `AndroidUSBFastboot`. Stopping `adb-server.service` is only required when switching to `USBADBDevice`.

## 5. Serial Safety & CI Interaction

In `hub/app/telemetry.py` today, polling runs every 30 s in order: SSH, then ADB (USB or TCP `:5555`), then serial.

* **Linux boards with SSH** do not need a Labgrid lock.
* **Direct serial reads without a lock (option b as written today):** The code skips serial when Labgrid reports a board as acquired (and previously online) and backs off if another process holds the port. However, Labgrid does not know when the dashboard service opens the serial device directly. Because a serial probe takes up to ~3 s (prompt check + paced write + up to 2.5 s read), there is a small, untested race window if a CI job acquires a board mid-probe.
* **Acquiring through Labgrid (option a):** Removes that race window. Our AOSP and Yocto pytest fixtures (`boards/zhihe-a210/pytest/conftest.py`) acquire boards using `labgrid-client reserve --wait` with a 900 s (15-minute) timeout, and `reserve` supports `--prio` so the dashboard service can queue behind CI (confirm priority ordering direction when implementing). A brief probe of a few seconds delays a queued CI job rather than failing it.
* **Polling interval & hygiene:** For boards checked through a Labgrid acquire, probe every few minutes rather than every 30 s, release any stale self-owned locks on startup, and avoid displaying the dashboard service's own probes as "in use" on the page.

## 6. Comparison: Central (a) vs. Decentralized (b) under Labgrid v26.1

| Dimension | Option (a): Central *(1 container, Tier 3)* | Option (b): Decentralized *(4 installs, Tier 2)* | Edge |
| :--- | :--- | :--- | :--- |
| **Linux boards (SSH)** | Direct SSH over shared subnet; no lock | Same | Tie |
| **Boards in a CI job** | Do not touch serial/ADB; show Labgrid holder (plus GitHub job progress later) | Same | Tie |
| **Idle Android — serial** | Short, low-priority Labgrid acquire every few minutes | Same, to avoid racing with CI *(direct USB read retains the ~3 s window)* | Tie |
| **Idle Android — USB ADB** | Short Labgrid acquire → connect to `<exporter>:<port>` → release *(can prefer ADB over serial to avoid noisy UART echo)* | Same *(no shared always-on `adb-server.service` alongside `v26.1` `ADBExport`)* | Tie *(was (b) under 26.0)* |
| **Faulted / non-SSH boards** | Short Labgrid acquire on idle boards, or simply report down | Same | Tie |
| **`riscv-runner` boards** | SSH needs no lock; add runner telemetry later if needed | Same | Tie |
| **Dashboard SSH to exporters** | Not needed *(if firewall allows `ser2net`/`adb` ports from Tier 3)* | Not needed | Tie |
| **Code changes required** | Reserve/acquire/release, startup lock cleanup, hide self-locks | Same lock code + per-exporter board filter + parameterized deploy | (a) |
| **Deploying updates** | RISE, anytime (1 container) | OSU-OSL via Chef, on all 4 hosts | (a) |
| **Accounts, keys, tokens, relay IDs** | 1 of each | 4 of each *(plus outbound HTTPS from exporters to relay)* | (a) |
| **Alignment with 3-tier plan** | Yes (Tier 3) | No (adds RISE service onto OSU-OSL Tier 2 hosts) | (a) |
| **Failure blast radius** | Container crash pauses updates for all ~100 data center boards until restart *(note: Tier 1 and Tier 3 are already single hosts)* | Crash pauses updates for 1 exporter's shelves (~25–30 boards) | (b) *(small)* |
| **Host load** | ~100 boards on 32+ cores / 64 GB RAM | ~25–30 boards per host | Tie in practice |

### Boards in a CI Job: Showing Progress Without Probing

Labgrid records **who** holds a board and **since when**, not whether the job is healthy or which step it is running. Once a board is acquired, the dashboard service should not interrupt serial or ADB. Instead, as a follow-up ([#8](https://github.com/riseproject-dev/developer-cloud/issues/8)), CI workflows can write their GitHub Actions run URL into the board's Labgrid comment (`labgrid-client set-comment`). Because both target repos are public, the central dashboard service can fetch the active job/step from GitHub using a single read-only token and ignore the comment once the board is released.

## 7. Proposed Phased Plan

1. **Now (OSL office lab stays on Labgrid 26.0):**
   * Finish switching the office dashboard service to a dedicated service account (`rise-dashboard`), leaving `adb-server.service` untouched for now.
   * Land [#10](https://github.com/riseproject-dev/developer-cloud/pull/10) (relay/page) and [#9](https://github.com/riseproject-dev/developer-cloud/pull/9) (location tracking and manual checks), keeping [#9](https://github.com/riseproject-dev/developer-cloud/pull/9) scoped to one service per coordinator (no 4-exporter rework).
2. **Central dashboard service features (works on 26.0 and 26.1):**
   * Add low-priority reserve/acquire/release for idle non-SSH boards (serial first), with startup lock cleanup and self-lock hiding.
   * Add CI job/step display via Labgrid comments + GitHub lookup (AOSP in this repo; Yocto in `riscv/meta-riscv`).
   * Follow-up rename PR (`hub` → `dashboard` service, drop `board-farm` names where safe) and `LG_TOKEN` → `LG_RESERVATION`.
3. **Data center bring-up (Labgrid v26.1 on new machines):**
   * Package and install `v26.1` on the new Tier 1 coordinator and Tier 2 exporters; install `adb` on Android exporters (e.g., Shelf 2).
   * Update the Tier 3 GitHub runner container to `v26.1` with a matching `adb` version.
   * Switch Android exporter config to `USBADBDevice`, update CI to Labgrid's `ADBDriver`, retire `adb-server.service`, and update the split-host paths in `aosp-zhihe-a210.yml` and `conftest.py` (`LG_COORDINATOR`, release directory, and exporter `adbkey.pub` delivery).
   * Deploy the single central dashboard service container on Tier 3 with its own `HUB_ID` and relay token. Optionally probe idle Android boards via ADB inside the same short acquire before falling back to serial.
4. **Later (optional):**
   * Upgrade the office lab host to `v26.1` after the data center has soaked (if still in use).
   * Integrate `riscv-runner` telemetry for runner boards.
   * Restrict the dashboard service's SSH key to a single read-only status script in the OSU-OSL base image.

## 8. Not Yet Verified

* Installed `protobuf` version on the office host, and Python/`protobuf` versions inside the Docker runner containers.
* Live run of Labgrid `v26.1` (tagged 2026-12-16) and AlmaLinux 10 RPM build.
* `adb` version parity between the runner container and the exporter hosts.
* Whether recent Android nightly builds bring up `eth0`.
* Live timing of a full `reserve` → `acquire` → read → `release` cycle alongside a running CI job, and the `--prio` ordering sign.
* Data center subnet allocation and firewall rules between Tier 3, Tier 1 (`20408`), Tier 2 (`ser2net` and dynamic `adb` ports), and the boards' SSH.
* Full tail output of `labgrid-client show` under `v26.1` against `hub/app/coordinator.py`.

## 9. Open Questions

1. **OSU-OSL:** Is packaging Labgrid `v26.1` for the new data center machines (leaving the office lab host on `26.0`) workable? Will the Tier 3 runner host be able to reach the boards over SSH, coordinator port `20408`, and the Tier 2 exporters' `ser2net` and dynamic `adb` ports?
2. **Android CI / Runner:** Is upgrading the runner container to `v26.1` (plus a matching `adb` version) and adopting `ADBDriver` preferred over patching `adb_driver.py` for SSH? Should Android exporters share one `adbkey` (for the `labgrid` user) or each generate their own?
3. **Labgrid locks & job progress:** Is everyone comfortable with short, lower-priority Labgrid locks for idle non-SSH boards, and with writing the GitHub run URL into `labgrid-client set-comment` for active CI jobs?
