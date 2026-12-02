const BRIDGE_BASE = "http://127.0.0.1:17890";
const STREAM_RE = /(\.(m3u8|mpd|mp4|m4v|webm|mov)(\?|#|$)|\/(hls|m3u8|manifest|master|playlist)\/)/i;
const IGNORE_URL_RE = /(doubleclick|google-analytics|googletagmanager|facebook\.com\/tr|ping\.gif|\.woff2?(\?|#|$)|\.ttf(\?|#|$))/i;
const SEGMENT_RE = /(init-|fragment-|\/seg[-_]|chunk[-_]|\d{3,5}\.(ts|m4s|js|css|woff|html)(\?|#|$))/i;
const AD_RE = /(?:promo|bpromo|banner|trailer|(?:^|[\/_\-.?&])ads?(?:[\/_\-.?&=0-9]|$))/i;

const VIDEO_MIME_RE = /^(video\/(mp4|webm|quicktime|x-flv|x-matroska|3gpp|mp2t)|application\/(vnd\.apple\.mpegurl|x-mpegurl|mpegurl|dash\+xml))/i;

const STORAGE_PREFIX = "tab_streams_";

function getBaseUrlKey(rawUrl) {
  try {
    const u = new URL(String(rawUrl));
    const pathLower = (u.pathname || "").toLowerCase();
    if (pathLower.endsWith("/videoplayback") || pathLower.endsWith(".php")) {
      const keep = [];
      for (const key of ["id", "v", "file", "data", "itag"]) {
        const val = u.searchParams.get(key);
        if (val) keep.push(`${key}=${val}`);
      }
      return `${u.origin}${u.pathname}${keep.length ? "?" + keep.join("&") : ""}`;
    }
    return `${u.origin}${u.pathname}`;
  } catch {
    return String(rawUrl || "").split(/[?#]/)[0];
  }
}

function streamRank(item) {
  if (item.is_ad || item.is_promo) return 4;
  if (item.is_drm) return 3;
  if (item.is_master) return 0;
  const s = (item.stream_url || "").toLowerCase();
  if (/master\.(txt|m3u8)|index\.m3u8/i.test(s)) return 1;
  return 2;
}

function sortStreams(list) {
  return [...list].sort((a, b) => {
    const ra = streamRank(a);
    const rb = streamRank(b);
    if (ra !== rb) return ra - rb;
    return (Number(b.duration_sec) || 0) - (Number(a.duration_sec) || 0);
  });
}

async function getTabStreams(tabId) {
  if (tabId == null || tabId < 0) return [];
  const key = STORAGE_PREFIX + tabId;
  const res = await chrome.storage.session.get(key);
  return Array.isArray(res[key]) ? res[key] : [];
}

async function setTabStreams(tabId, streams) {
  if (tabId == null || tabId < 0) return;
  const key = STORAGE_PREFIX + tabId;
  await chrome.storage.session.set({ [key]: streams });
  await updateBadge(tabId, streams.length);
}

async function updateBadge(tabId, count) {
  try {
    await chrome.action.setBadgeBackgroundColor({ tabId, color: "#0078D4" });
    await chrome.action.setBadgeText({ tabId, text: count > 0 ? String(count) : "" });
  } catch {}
}

async function readCookiesHeader(url) {
  try {
    if (!url || !url.startsWith("http")) return "";
    const cookies = await chrome.cookies.getAll({ url });
    if (!cookies || !cookies.length) return "";
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function sendToBridge(payload) {
  const resp = await fetch(`${BRIDGE_BASE}/api/capture`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) throw new Error(`Bridge HTTP ${resp.status}`);
  return await resp.json();
}

async function buildPayloadForTab(tab, streamUrl = "", opts = {}) {
  const pageUrl = tab?.url || "";
  const title = tab?.title || "";
  const cookies = await readCookiesHeader(pageUrl || streamUrl);
  let referer = opts.referer || pageUrl;
  if (!referer && streamUrl) {
    try { referer = new URL(streamUrl).origin + "/"; } catch { referer = ""; }
  }
  let origin = opts.origin || "";
  if (!origin && (referer || pageUrl)) {
    try { origin = new URL(referer || pageUrl).origin; } catch { origin = ""; }
  }
  const userAgent = opts.userAgent || (typeof navigator !== "undefined" ? navigator.userAgent : "") || "";
  const drmFlag = Boolean(opts.is_drm || /cenc/i.test(streamUrl || ""));
  const adFlag = Boolean(opts.is_ad || AD_RE.test(streamUrl || ""));
  const isMaster = Boolean(opts.is_master);

  return {
    url: pageUrl,
    stream_url: streamUrl,
    title,
    cookies,
    referer,
    origin,
    userAgent,
    detected_by: opts.detected_by || "",
    is_drm: drmFlag,
    is_master: isMaster,
    quality: opts.quality || "",
    duration_sec: Number(opts.duration_sec) || 0,
    duration_text: opts.duration_text || "",
    is_ad: adFlag,
  };
}

async function recordStream(details, reason = "") {
  try {
    const {
      tabId,
      url,
      initiator,
      documentUrl,
      origin: reqOrigin,
      userAgent: reqUa,
      is_drm: reqIsDrm,
      is_master: reqIsMaster,
      quality: reqQuality,
      duration_sec: reqDurationSec,
      duration_text: reqDurationText,
      is_ad: reqIsAd,
    } = details;

    if (tabId < 0 || !url || !url.startsWith("http")) return;
    if (url.startsWith(BRIDGE_BASE)) return;
    if (IGNORE_URL_RE.test(url) || SEGMENT_RE.test(url)) return;

    const existing = await getTabStreams(tabId);
    const baseKey = getBaseUrlKey(url);
    const prevIdx = existing.findIndex(
      (item) => (item.base_key || getBaseUrlKey(item.stream_url)) === baseKey
    );

    let tab = null;
    try { tab = await chrome.tabs.get(tabId); } catch { tab = null; }

    const isAd = Boolean(reqIsAd || AD_RE.test(url));
    const isDrm = Boolean(reqIsDrm || /cenc/i.test(url));
    const isMaster = Boolean(reqIsMaster);
    const frameOrigin = documentUrl || initiator || tab?.url || "";
    let resolvedOrigin = reqOrigin || "";
    if (!resolvedOrigin && frameOrigin) {
      try { resolvedOrigin = new URL(frameOrigin).origin; } catch { resolvedOrigin = ""; }
    }
    const resolvedUa = reqUa || (typeof navigator !== "undefined" ? navigator.userAgent : "") || "";

    const prev = prevIdx >= 0 ? existing[prevIdx] : null;
    const mergedEntry = {
      base_key: baseKey,
      stream_url: url,
      url: tab?.url || prev?.url || frameOrigin,
      title: (isAd ? "[PROMO] " : "") + (tab?.title || prev?.title?.replace(/^\[PROMO\]\s*/, "") || ""),
      referer: frameOrigin || prev?.referer || "",
      origin: resolvedOrigin || prev?.origin || "",
      userAgent: resolvedUa || prev?.userAgent || "",
      is_promo: isAd,
      is_ad: isAd || Boolean(prev?.is_ad),
      is_drm: isDrm || Boolean(prev?.is_drm),
      is_master: isMaster || Boolean(prev?.is_master),
      quality: reqQuality || prev?.quality || "",
      duration_sec: Math.max(Number(reqDurationSec) || 0, Number(prev?.duration_sec) || 0),
      duration_text: reqDurationText || prev?.duration_text || "",
      detected_by: reason || prev?.detected_by || "",
      detected_at: new Date().toLocaleTimeString(),
    };

    // Skip storage update if base URL existed and no meaningful metadata changed
    if (
      prev &&
      prev.stream_url === mergedEntry.stream_url &&
      prev.is_master === mergedEntry.is_master &&
      prev.quality === mergedEntry.quality &&
      prev.duration_sec === mergedEntry.duration_sec &&
      prev.is_drm === mergedEntry.is_drm &&
      prev.is_ad === mergedEntry.is_ad
    ) {
      return;
    }

    const nextList = prevIdx >= 0
      ? existing.map((it, idx) => (idx === prevIdx ? mergedEntry : it))
      : [mergedEntry, ...existing];

    const sorted = sortStreams(nextList).slice(0, 30);
    await setTabStreams(tabId, sorted);

    const cfg = await chrome.storage.local.get({ autoSend: false });
    if (cfg.autoSend && !mergedEntry.is_ad) {
      const payload = await buildPayloadForTab(
        tab || { url: mergedEntry.url, title: mergedEntry.title },
        mergedEntry.stream_url,
        mergedEntry
      );
      await sendToBridge(payload).catch(() => {});
    }
  } catch {}
}

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (STREAM_RE.test(details.url)) {
      recordStream(details, "url_pattern");
    }
  },
  { urls: ["<all_urls>"] }
);

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0 || !details.responseHeaders) return;
    const ctHeader = details.responseHeaders.find(
      (h) => h.name && h.name.toLowerCase() === "content-type"
    );
    const ct = (ctHeader?.value || "").split(";")[0].trim();
    if (VIDEO_MIME_RE.test(ct)) {
      recordStream(details, `mime:${ct}`);
    }
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);

chrome.tabs.onRemoved.addListener(async (tabId) => {
  await chrome.storage.session.remove(STORAGE_PREFIX + tabId);
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo) => {
  if (changeInfo.status === "loading" && changeInfo.url) {
    await setTabStreams(tabId, []);
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg?.type === "GET_TAB_STREAMS") {
      const streams = sortStreams(await getTabStreams(msg.tabId));
      const cfg = await chrome.storage.local.get({ autoSend: false, hideAds: false });
      sendResponse({
        ok: true,
        streams,
        autoSend: Boolean(cfg.autoSend),
        hideAds: Boolean(cfg.hideAds),
      });
      return;
    }
    if (msg?.type === "CLEAR_TAB_STREAMS") {
      await setTabStreams(msg.tabId, []);
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "SET_AUTO_SEND") {
      await chrome.storage.local.set({ autoSend: Boolean(msg.autoSend) });
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "SET_HIDE_ADS") {
      await chrome.storage.local.set({ hideAds: Boolean(msg.hideAds) });
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "CHECK_BRIDGE") {
      try {
        const res = await fetch(`${BRIDGE_BASE}/api/health`);
        const data = await res.json();
        sendResponse({ ok: Boolean(res.ok && data?.ok) });
      } catch {
        sendResponse({ ok: false });
      }
      return;
    }
    if (msg?.type === "HLS_HOOK_DETECTED") {
      const tabId = _sender?.tab?.id;
      if (tabId != null && tabId >= 0 && msg.url) {
        const isDash =
          msg.streamType === "dash" ||
          /(\.mpd(\?|#|$)|manifest\.mpd)/i.test(msg.url);
        const reason = isDash ? "mpegdash" : "hls-hook";
        await recordStream(
          {
            tabId,
            url: msg.url,
            documentUrl: msg.referer || _sender?.url || "",
            initiator: msg.origin || _sender?.origin || "",
            origin: msg.origin || "",
            userAgent: msg.userAgent || "",
            is_drm: Boolean(msg.is_drm || /cenc/i.test(msg.url)),
            is_master: Boolean(msg.is_master),
            quality: msg.quality || "",
            duration_sec: Number(msg.duration_sec) || 0,
            duration_text: msg.duration_text || "",
            is_ad: Boolean(msg.is_ad),
          },
          reason
        );
      }
      sendResponse({ ok: true });
      return;
    }
    if (msg?.type === "SEND_CAPTURE") {
      try {
        const [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
        const tab = msg.tab || activeTab;
        const payload = await buildPayloadForTab(tab, msg.stream_url || "", msg);
        const result = await sendToBridge(payload);
        sendResponse({ ok: true, result });
      } catch (err) {
        sendResponse({ ok: false, error: err?.message || "Bridge unreachable" });
      }
      return;
    }
    sendResponse({ ok: false, error: "Unknown message type" });
  })();
  return true;
});
