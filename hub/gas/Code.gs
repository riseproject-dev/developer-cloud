/**
 * RISE Developer Cloud Hub — Google Apps Script Cache Relay (Code.gs)
 *
 * Each Hub (`hub.py`, one per location) pushes its state here with `doPost(e)`:
 *   - every 3 s:  { type: "reservations", token, hub, ..., reservations }
 *   - every 30 s: { type: "telemetry",    token, hub, ..., boards, events }
 * The relay keeps the latest state of every Hub in `CacheService` and serves
 * all of them, merged into one list, to the public page with `doGet(e)`.
 *
 * Hubs and tokens (Project Settings -> Script Properties, never in source):
 *   PUSH_TOKEN_<HUB ID>  one property per Hub, for example
 *                        PUSH_TOKEN_OSU_OSL_DATACENTER for the Hub that sends
 *                        hub: "osu-osl-datacenter". A Hub can only write its
 *                        own state. Adding a Hub needs no code change.
 *   PUSH_TOKEN           token of a Hub that does not send a hub ID yet.
 *   LEGACY_HUB_ID        (optional) the hub ID such a Hub is stored under.
 *                        Default: "default".
 * A change to the properties takes effect within five minutes.
 */

const CACHE_TTL_SECONDS = 21600; // 6 hours (maximum allowed by CacheService)
const CONFIG_TTL_SECONDS = 300;
const MAX_VALUE_CHARS = 90000;   // CacheService refuses values over 100 KB
const CHUNK_CHARS = 60000;       // boards of one Hub are stored in chunks of this size
const MAX_CHUNKS = 40;
const MAX_EVENTS = 50;
const STALE_AFTER_MS = 120000;   // a Hub that has pushed nothing for this long is reported as stale
const DEFAULT_LEGACY_HUB = "default";

const KEY_CONFIG = "__relay_config__";
// Written by the relay before it could tell Hubs apart; still read, so that
// an update of this script does not blank the page.
const OLD_KEY_RESERVATIONS = "hub_reservations";
const OLD_KEY_TELEMETRY = "hub_telemetry";

function telKey_(hubId) { return "tel:" + hubId; }
function telChunkKey_(hubId, index) { return "tel:" + hubId + ":" + index; }
function resKey_(hubId) { return "res:" + hubId; }

/**
 * A hub ID is lower case letters, digits and "-" (at most 40 characters).
 * Returns "" for anything else.
 */
function hubIdFrom_(text) {
  const id = String(text === undefined || text === null ? "" : text).toLowerCase().replace(/_/g, "-");
  return /^[a-z0-9][a-z0-9-]{0,39}$/.test(id) ? id : "";
}

/**
 * Reads the Hubs and their tokens from Script Properties (cached for a few
 * minutes). Returns { legacyHub, tokens: { hubId: [token, ...] } }.
 */
function loadConfig_(cache) {
  const cached = cache.get(KEY_CONFIG);
  if (cached) {
    try {
      return JSON.parse(cached);
    } catch (err) {
      // fall through and rebuild
    }
  }
  const props = PropertiesService.getScriptProperties().getProperties();
  const legacyHub = hubIdFrom_(props.LEGACY_HUB_ID) || DEFAULT_LEGACY_HUB;
  const tokens = {};
  Object.keys(props).forEach(function (name) {
    if (name.indexOf("PUSH_TOKEN_") !== 0 || !props[name]) return;
    const id = hubIdFrom_(name.slice("PUSH_TOKEN_".length));
    if (id) tokens[id] = [props[name]];
  });
  if (props.PUSH_TOKEN) {
    tokens[legacyHub] = (tokens[legacyHub] || []).concat([props.PUSH_TOKEN]);
  }
  const config = { legacyHub: legacyHub, tokens: tokens };
  cache.put(KEY_CONFIG, JSON.stringify(config), CONFIG_TTL_SECONDS);
  return config;
}

/** The legacy Hub first, then the others by name. */
function hubIds_(config) {
  return Object.keys(config.tokens).sort(function (a, b) {
    if (a === config.legacyHub) return -1;
    if (b === config.legacyHub) return 1;
    return a < b ? -1 : (a > b ? 1 : 0);
  });
}

/**
 * Constant-time string comparison to prevent timing side-channels.
 */
function tokensMatch_(provided, expected) {
  if (!provided || !expected || typeof provided !== "string" || typeof expected !== "string") {
    return false;
  }
  if (provided.length !== expected.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < provided.length; i++) {
    diff |= provided.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return diff === 0;
}

function anyTokenMatches_(provided, expectedList) {
  let ok = false;
  (expectedList || []).forEach(function (expected) {
    if (tokensMatch_(provided, expected)) ok = true;
  });
  return ok;
}

/**
 * Formats a JSON HTTP response with CORS support via ContentService.
 */
function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function parse_(text) {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch (err) {
    return null;
  }
}

function text_(value) {
  return value === undefined || value === null ? "" : String(value);
}

/**
 * Splits a list of boards into JSON arrays that each fit in one cache value.
 * Returns null when one board, or the whole list, is too large to store.
 */
function chunkBoards_(boards) {
  const chunks = [];
  let current = [];
  let size = 2;
  for (let i = 0; i < boards.length; i++) {
    const text = JSON.stringify(boards[i]);
    if (text.length > CHUNK_CHARS) return null;
    if (current.length > 0 && size + text.length + 1 > CHUNK_CHARS) {
      chunks.push("[" + current.join(",") + "]");
      current = [];
      size = 2;
    }
    current.push(text);
    size += text.length + 1;
  }
  if (current.length > 0) chunks.push("[" + current.join(",") + "]");
  return chunks.length <= MAX_CHUNKS ? chunks : null;
}

/**
 * Handles POST requests from a Hub (`hub/app/relay.py`).
 */
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonResponse_({ status: "error", message: "Empty POST body" });
    }

    const payload = JSON.parse(e.postData.contents);
    const cache = CacheService.getScriptCache();
    const config = loadConfig_(cache);

    // A Hub that does not name itself is the legacy Hub.
    const namesItself = payload.hub !== undefined && payload.hub !== null && payload.hub !== "";
    const hubId = namesItself ? hubIdFrom_(payload.hub) : config.legacyHub;
    if (!hubId || !anyTokenMatches_(payload.token, config.tokens[hubId])) {
      return jsonResponse_({ status: "unauthorized", message: "Invalid hub ID or push token" });
    }

    const now = Date.now();
    const head = {
      hub: hubId,
      site: text_(payload.site),
      area: text_(payload.area),
      coordinator: text_(payload.coordinator),
      updated_at: payload.updated_at || now,
      received_at: now,
    };

    if (payload.type === "reservations" && payload.reservations && typeof payload.reservations === "object") {
      const text = JSON.stringify(Object.assign({}, head, { reservations: payload.reservations }));
      if (text.length > MAX_VALUE_CHARS) {
        return jsonResponse_({ status: "error", message: "Reservations payload too large" });
      }
      cache.put(resKey_(hubId), text, CACHE_TTL_SECONDS);
      return jsonResponse_({ status: "ok", updated: "reservations", hub: hubId });
    }

    if (payload.type === "telemetry" && Array.isArray(payload.boards)) {
      const chunks = chunkBoards_(payload.boards);
      if (chunks === null) {
        return jsonResponse_({ status: "error", message: "Telemetry payload too large" });
      }
      let events = Array.isArray(payload.events) ? payload.events.slice(0, MAX_EVENTS) : [];
      let meta = "";
      while (true) {
        meta = JSON.stringify(Object.assign({}, head, { chunks: chunks.length, boards: payload.boards.length, events: events }));
        if (meta.length <= MAX_VALUE_CHARS || events.length === 0) break;
        events = events.slice(0, Math.floor(events.length / 2));
      }
      // One call for the summary and all chunks, so a reader does not see half an update.
      const values = {};
      for (let i = 0; i < chunks.length; i++) {
        values[telChunkKey_(hubId, i)] = chunks[i];
      }
      values[telKey_(hubId)] = meta;
      cache.putAll(values, CACHE_TTL_SECONDS);
      return jsonResponse_({ status: "ok", updated: "telemetry", hub: hubId, boards: payload.boards.length });
    }

    return jsonResponse_({ status: "error", message: "Unknown payload type" });
  } catch (err) {
    return jsonResponse_({ status: "error", message: String(err) });
  }
}

/**
 * Boards of one Hub with the freshest (3 s) reservation state laid over the
 * (30 s) telemetry. Every board is tagged with the Hub it came from.
 */
function hubBoards_(hubId, boards, reservationsMap) {
  let result;
  if (boards.length === 0 && Object.keys(reservationsMap).length > 0) {
    // Only reservations have arrived before the first telemetry push:
    // make minimal board entries so the page still renders immediately.
    result = Object.keys(reservationsMap).sort().map(function (name) {
      const r = reservationsMap[name];
      return {
        name: name,
        short_name: name,
        status: r.status || "idle",
        acquired_by: r.acquired_by || null,
        tags: r.tags || {},
        last_changed_at: r.last_changed_at || null,
        is_online: r.status !== "offline",
      };
    });
  } else {
    result = boards.map(function (board) {
      const latestRes = reservationsMap[board.name];
      if (latestRes) {
        board.status = latestRes.status || board.status;
        board.acquired_by = latestRes.acquired_by !== undefined ? latestRes.acquired_by : board.acquired_by;
        if (latestRes.tags) {
          board.tags = latestRes.tags;
        }
        board.last_changed_at = latestRes.last_changed_at || board.last_changed_at;
      }
      return board;
    });
  }
  result.forEach(function (board) {
    board.hub = hubId;
  });
  return result;
}

/**
 * Handles GET requests from the public `index.html` page: the boards and
 * events of all Hubs in one list, plus one entry per Hub in `hubs` that says
 * when it last pushed and whether it has gone quiet.
 */
function doGet(e) {
  try {
    const cache = CacheService.getScriptCache();
    const config = loadConfig_(cache);
    const hubIds = hubIds_(config);
    const now = Date.now();

    const keys = [OLD_KEY_TELEMETRY, OLD_KEY_RESERVATIONS];
    hubIds.forEach(function (id) {
      keys.push(telKey_(id), resKey_(id));
    });
    const raw = cache.getAll(keys);

    const metas = {};
    const chunkKeys = [];
    hubIds.forEach(function (id) {
      const meta = parse_(raw[telKey_(id)]);
      metas[id] = meta;
      for (let i = 0; meta && i < (meta.chunks || 0); i++) {
        chunkKeys.push(telChunkKey_(id, i));
      }
    });
    const rawChunks = chunkKeys.length > 0 ? cache.getAll(chunkKeys) : {};

    let boards = [];
    let events = [];
    const hubs = [];
    const coordinators = [];
    let telemetryUpdatedAt = null;
    let reservationsUpdatedAt = null;

    hubIds.forEach(function (id) {
      let tel = metas[id];
      let res = parse_(raw[resKey_(id)]);
      let hubBoards = [];
      let complete = true;
      if (tel) {
        for (let i = 0; i < (tel.chunks || 0); i++) {
          const chunk = parse_(rawChunks[telChunkKey_(id, i)]);
          if (Array.isArray(chunk)) {
            hubBoards = hubBoards.concat(chunk);
          } else {
            complete = false; // a chunk was dropped from the cache; the next push restores it
          }
        }
      }
      if (id === config.legacyHub) {
        // State stored by the previous version of this script.
        if (!tel) {
          const old = parse_(raw[OLD_KEY_TELEMETRY]);
          if (old && Array.isArray(old.boards)) {
            tel = old;
            hubBoards = old.boards;
          }
        }
        if (!res) res = parse_(raw[OLD_KEY_RESERVATIONS]);
      }
      if (!tel && !res) return; // this Hub has not pushed anything in the last six hours

      const merged = hubBoards_(id, hubBoards, (res && res.reservations) || {});
      boards = boards.concat(merged);

      ((tel && Array.isArray(tel.events)) ? tel.events : []).forEach(function (ev) {
        // Event ids are only unique within one Hub.
        const copy = Object.assign({}, ev, { hub: id });
        if (ev.id !== undefined && ev.id !== null) copy.id = id + ":" + ev.id;
        events.push(copy);
      });

      const telAt = tel ? (tel.updated_at || null) : null;
      const resAt = res ? (res.updated_at || null) : null;
      if (telAt && (telemetryUpdatedAt === null || telAt > telemetryUpdatedAt)) telemetryUpdatedAt = telAt;
      if (resAt && (reservationsUpdatedAt === null || resAt > reservationsUpdatedAt)) reservationsUpdatedAt = resAt;

      const lastPush = Math.max(
        tel ? (tel.received_at || tel.updated_at || 0) : 0,
        res ? (res.received_at || res.updated_at || 0) : 0
      );
      const coordinator = (res && res.coordinator) || (tel && tel.coordinator) || "";
      if (coordinator && coordinators.indexOf(coordinator) < 0) coordinators.push(coordinator);
      hubs.push({
        id: id,
        site: (tel && tel.site) || (res && res.site) || "",
        area: (tel && tel.area) || (res && res.area) || "",
        coordinator: coordinator,
        telemetry_updated_at: telAt,
        reservations_updated_at: resAt,
        last_push_at: lastPush || null,
        boards: merged.length,
        complete: complete,
        stale: now - lastPush > STALE_AFTER_MS,
      });
    });

    events.sort(function (a, b) {
      const x = text_(a.created_at);
      const y = text_(b.created_at);
      return x < y ? 1 : (x > y ? -1 : 0);
    });

    return jsonResponse_({
      status: "ok",
      coordinator: coordinators.join(", "),
      reservations_updated_at: reservationsUpdatedAt,
      telemetry_updated_at: telemetryUpdatedAt,
      boards: boards,
      events: events.slice(0, MAX_EVENTS),
      hubs: hubs,
    });
  } catch (err) {
    return jsonResponse_({ status: "error", message: String(err), boards: [], events: [], hubs: [] });
  }
}
