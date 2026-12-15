# Google Apps Script Cache Relay (`hub/gas`)

This folder contains the stateless cache relay (`Code.gs`) for hosting a public **RISE Board Farm Hub** dashboard without exposing the OSU OSL lab controller to inbound public traffic.

## Architecture

```text
[Hub at location A: hub.py]          [Hub at location B: hub.py]
   ├── Every 3s:  POSTs reservation state     (same, with its own
   └── Every 30s: POSTs telemetry + events     hub ID and token)
          │                                       │
          ▼                                       ▼
[Google Apps Script (`Code.gs` + `CacheService`): latest state per Hub]
          │
          ▼
[Public Static `index.html` (e.g. GitHub Pages)]
   └── Polls GET `<GAS_EXEC_URL>` every 15s: all Hubs merged into one list
```

- Each Hub's state is stored apart, under its **hub ID** (for example `osu-osl-office`), and a Hub can only write its own state.
- A Hub's boards are stored in chunks, so one Hub is not limited by the 100 KB that `CacheService` allows per entry.
- The answer to the page keeps its old fields (`boards`, `events`, `coordinator`, ...). Each board and event also says which Hub it came from (`hub`), and a `hubs` list says when each Hub last pushed and whether it has gone quiet (`stale`: nothing for two minutes).
- A Hub that does not send a hub ID (any Hub older than this change) keeps working with the existing `PUSH_TOKEN`.

---

## Setup Instructions (5 Minutes)

### 1. Generate the Secret Token on the Labgrid Controller Host
SSH into the labgrid controller and create the shared token file under `/opt/board-farm-hub/tokens` (never committed to Git):

```bash
sudo mkdir -p /opt/board-farm-hub/tokens
sudo chown -R $USER /opt/board-farm-hub
chmod 700 /opt/board-farm-hub/tokens
openssl rand -hex 32 > /opt/board-farm-hub/tokens/gas.token
chmod 600 /opt/board-farm-hub/tokens/gas.token
cat /opt/board-farm-hub/tokens/gas.token
```

Copy the printed 64-character hex string for Step 2.

### 2. Create and Configure the Google Apps Script Project
1. Using a personal `@gmail.com` account (so external users can access the deployed web app), open [https://script.google.com](https://script.google.com) and click **New project**.
2. Paste the contents of [`Code.gs`](./Code.gs) into the editor (`Code.gs`) and press **Ctrl+S / Cmd+S**.
3. Click **Project Settings (⚙️ gear icon)** on the left sidebar:
   * Scroll down to **Script Properties** and click **Add script property**.
   * **Property**: `PUSH_TOKEN_<HUB ID>`, the hub ID in upper case with `_` for `-`. For the Hub `osu-osl-office` that is `PUSH_TOKEN_OSU_OSL_OFFICE`.
     For a Hub program that does not send a hub ID yet, name the property `PUSH_TOKEN` instead.
   * **Value**: *(paste the 64-character token from Step 1)*
   * Click **Save script properties**.

### 3. Deploy as a Public Web App
1. In the top right of the Apps Script editor, click **Deploy → New deployment**.
2. Click the gear icon next to **Select type** and choose **Web app**.
3. Set:
   * **Execute as**: `Me`
   * **Who has access**: `Anyone`
4. Click **Deploy**, authorize the script when prompted, and copy the **Web app URL** (`https://script.google.com/macros/s/.../exec`).

### 4. Configure the URL in `config.py` and `static/index.html`
1. In [`hub/app/config.py`](../app/config.py), put your Web app URL in `REMOTE_RELAYS`:
   ```python
   REMOTE_RELAYS = [
       (
           "https://script.google.com/macros/s/<YOUR_DEPLOYMENT_ID>/exec",
           "/opt/board-farm-hub/tokens/gas.token",
       ),
   ]
   ```
2. In [`hub/static/index.html`](../static/index.html), set `DEFAULT_REMOTE_API_URL` (or pass `?api=<URL>` in the browser address bar):
   ```javascript
   const DEFAULT_REMOTE_API_URL = "https://script.google.com/macros/s/<YOUR_DEPLOYMENT_ID>/exec";
   ```
3. Redeploy `hub/` to the controller with `./deploy.sh`.

---

## Script Properties

| Property | Meaning |
| :--- | :--- |
| `PUSH_TOKEN_<HUB ID>` | Token of one Hub. One property per Hub. |
| `PUSH_TOKEN` | Token of a Hub that does not send a hub ID. |
| `LEGACY_HUB_ID` | Optional. The hub ID that such a Hub is stored under (default `default`). |

A hub ID is lower case letters, digits and `-`, at most 40 characters. A change to the properties takes effect within five minutes.

## Updating the Script on an Existing Deployment

The web app URL must stay the same, because the Hubs and the public page use it.

1. Open the Apps Script project, replace the contents of `Code.gs` with the new version and save.
2. Click **Deploy → Manage deployments**, select the existing web app deployment and click the pencil (**Edit**).
3. Under **Version** choose **New version**, then click **Deploy**. Do not use **New deployment**: that creates a second URL.

To move a relay that was set up before Hubs had IDs, without a gap on the page:

1. Add the property `LEGACY_HUB_ID` with the ID the existing Hub will use (for example `osu-osl-office`). Keep `PUSH_TOKEN`.
2. Update the script as above. The existing Hub keeps pushing with no change, and the state stored by the old script is served until its next push.
3. Update the Hub program whenever convenient. It then sends the same hub ID, so its boards stay in the same place.

## Adding a Hub

1. Generate a token on the new Hub's host (Step 1 above).
2. Add the property `PUSH_TOKEN_<HUB ID>` with that token. No change to the script and no new deployment are needed.
3. Start the new Hub with its own hub ID. Its boards appear on the page within about five minutes.

## Tests

[`tests/relay_test.html`](./tests/relay_test.html) runs `Code.gs` in a browser with stand-ins for the Apps Script services. Open the file in a browser; the last line of the page says how many tests passed.
