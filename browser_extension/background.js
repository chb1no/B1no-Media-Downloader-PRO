const BRIDGE_BASE = "http://127.0.0.1:17890";
const STREAM_RE = /(\.(m3u8|mpd|mp4|m4v|webm|mov)(\?|#|$)|\/(hls|m3u8|manifest|master|playlist)\/)/i;
const IGNORE_URL_RE = /(doubleclick|google-analytics|googletagmanager|facebook\.com\/tr|ping\.gif|\.woff2?(\?|#|$)|\.ttf(\?|#|$))/i;
const SEGMENT_RE = /(init-|fragment-|\/seg[-_]|chunk[-_]|\d{3,5}\.(ts|m4s|js|css|woff|html)(\?|#|$))/i;
const AD_RE = /(?:promo|bpromo|banner|trailer|(?:^|[\/_\-.?&])ads?(?:[\/_\-.?&=0-9]|$))/i;

const VIDEO_MIME_RE = /^(video\/(mp4|webm|quicktime|x-flv|x-matroska|3gpp|mp2t)|application\/(vnd\.apple\.mpegurl|x-mpegurl|mpegurl|dash\+xml))/i;

const STORAGE_PREFIX = "tab_streams_";

function getBaseUrlKey(rawUrl) {
  return String(rawUrl || "").split(/[?#]/)[0];
}

function getStreamDomain(rawUrl) {
  try {
    return new URL(String(rawUrl)).hostname.toLowerCase().replace(/^www\./, "");
  } catch {
    return "";
  }
}

function isMasterStream(item) {
  if (!item || item.is_ad || item.is_promo || item.is_drm) return false;
  const s = (item.stream_url || "").toLowerCase();
  return Boolean(item.is_master) || /(?:^|\/)master\.(txt|m3u8)(\?|#|$)/i.test(s);
}

function getStreamKind(item) {
  const s = (item?.stream_url || "").toLowerCase();
  const by = (item?.detected_by || "").toLowerCase();
  if (item?.is_ad || item?.is_promo || AD_RE.test(s)) return "AD";
  if (item?.is_drm || /cenc/i.test(s)) return "DRM";
  if (/(\.mpd(\?|#|$)|manifest\.mpd)/i.test(s) || by.includes("mpegdash")) return "DASH";
  if (
    item?.is_master ||
    /(\.m3u8(\?|#|$)|master\.(txt|m3u8)|index\.(txt|m3u8)|playlist\.(txt|m3u8)|\/(hls|m3u8|manifest)\/)/i.test(s) ||
    by.includes("hls")
  ) {
    return "HLS";
  }
  return "MEDIA";
}

function hasSameDuration(a, b) {
  const da = Number(a?.duration_sec) || 0;
  const db = Number(b?.duration_sec) || 0;
  if (da > 0 && db > 0 && da === db) return true;
  const ta = (a?.duration_text || "").trim();
  const tb = (b?.duration_text || "").trim();
  return Boolean(ta && tb && ta === tb);
}

function mergeStreamEntries(prev, incoming, preferIncomingUrl = true) {
  const useIncoming = Boolean(preferIncomingUrl);
  return {
    ...(useIncoming ? prev : incoming),
    ...(useIncoming ? incoming : prev),
    base_key: (useIncoming ? incoming.base_key : prev.base_key) || prev.base_key || incoming.base_key || "",
    stream_url: (useIncoming ? incoming.stream_url : prev.stream_url) || prev.stream_url || incoming.stream_url || "",
    url: (useIncoming ? incoming.url : prev.url) || prev.url || incoming.url || "",
    page_title: incoming.page_title || prev.page_title || "",
    title: (useIncoming ? incoming.title : prev.title) || prev.title || incoming.title || "",
    referer: incoming.referer || prev.referer || "",
    origin: incoming.origin || prev.origin || "",
    userAgent: incoming.userAgent || prev.userAgent || "",
    is_promo: Boolean(prev.is_promo || incoming.is_promo),
    is_ad: Boolean(prev.is_ad || incoming.is_ad),
    is_drm: Boolean(prev.is_drm || incoming.is_drm),
    is_master: Boolean(prev.is_master || incoming.is_master),
    quality: (useIncoming ? incoming.quality || prev.quality : prev.quality || incoming.quality) || "",
    duration_sec: Math.max(Number(prev.duration_sec) || 0, Number(incoming.duration_sec) || 0),
    duration_text: prev.duration_text || incoming.duration_text || "",
    detected_by: (useIncoming ? incoming.detected_by || prev.detected_by : prev.detected_by || incoming.detected_by) || "",
    detected_at: incoming.detected_at || prev.detected_at || "",
  };
}

function consolidateStreamList(list) {
  const out = [];
  for (const rawItem of list) {
    if (!rawItem?.stream_url) continue;
    const item = { ...rawItem, base_key: rawItem.base_key || getBaseUrlKey(rawItem.stream_url) };
    const domain = getStreamDomain(item.stream_url);
    const kind = getStreamKind(item);
    const itemIsMaster = isMasterStream(item);

    const baseIdx = out.findIndex((it) => (it.base_key || getBaseUrlKey(it.stream_url)) === item.base_key);
    if (baseIdx >= 0) {
      out[baseIdx] = mergeStreamEntries(out[baseIdx], item, true);
      continue;
    }

    if (!itemIsMaster && kind === "HLS" && domain) {
      const masterIdx = out.findIndex((it) => getStreamDomain(it.stream_url) === domain && isMasterStream(it));
      if (masterIdx >= 0) {
        out[masterIdx] = mergeStreamEntries(out[masterIdx], item, false);
        continue;
      }
    }

    if (domain && kind !== "AD" && kind !== "DRM") {
      const sameDurIdx = out.findIndex(
        (it) => getStreamDomain(it.stream_url) === domain && getStreamKind(it) === kind && hasSameDuration(it, item)
      );
      if (sameDurIdx >= 0) {
        const keepPrevUrl = isMasterStream(out[sameDurIdx]) && !itemIsMaster;
        out[sameDurIdx] = mergeStreamEntries(out[sameDurIdx], item, !keepPrevUrl);
        continue;
      }
    }

    let merged = item;
    if (itemIsMaster && domain) {
      for (let i = out.length - 1; i >= 0; i--) {
        if (getStreamDomain(out[i].stream_url) === domain && getStreamKind(out[i]) === "HLS" && !isMasterStream(out[i])) {
          merged = mergeStreamEntries(out[i], merged, true);
          out.splice(i, 1);
        }
      }
    }
    out.push(merged);
  }
  return out;
}

function streamRank(item) {
  if (item.is_ad || item.is_promo) return 4;
  if (item.is_drm) return 3;
  if (isMasterStream(item)) return 0;
  const s = (item.stream_url || "").toLowerCase();
  if (/index\.m3u8/i.test(s)) return 1;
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
  const rawPageTitle = (opts.page_title || tab?.title || "").trim();
  const title = (opts.title || rawPageTitle || "").trim();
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
    page_title: rawPageTitle,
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
    const isAd = Boolean(reqIsAd || AD_RE.test(url));
    const isDrm = Boolean(reqIsDrm || /cenc/i.test(url));
    const isMaster = Boolean(reqIsMaster) || (!isAd && !isDrm && /(?:^|\/)master\.(txt|m3u8)(\?|#|$)/i.test(url));
    const durSec = Number(reqDurationSec) || 0;

    let tab = null;
    try { tab = await chrome.tabs.get(tabId); } catch { tab = null; }

    const frameOrigin = documentUrl || initiator || tab?.url || "";
    let resolvedOrigin = reqOrigin || "";
    if (!resolvedOrigin && frameOrigin) {
      try { resolvedOrigin = new URL(frameOrigin).origin; } catch { resolvedOrigin = ""; }
    }
    const resolvedUa = reqUa || (typeof navigator !== "undefined" ? navigator.userAgent : "") || "";
    const cleanPageTitle = (tab?.title || "").trim();

    const incoming = {
      base_key: baseKey,
      stream_url: url,
      url: tab?.url || frameOrigin,
      page_title: cleanPageTitle,
      title: (isAd ? "[PROMO] " : "") + cleanPageTitle,
      referer: frameOrigin || "",
      origin: resolvedOrigin || "",
      userAgent: resolvedUa || "",
      is_promo: isAd,
      is_ad: isAd,
      is_drm: isDrm,
      is_master: isMaster,
      quality: reqQuality || "",
      duration_sec: durSec,
      duration_text: reqDurationText || "",
      detected_by: reason || "",
      detected_at: new Date().toLocaleTimeString(),
    };

    const inDomain = getStreamDomain(url);
    const inKind = getStreamKind(incoming);
    const suppressedByMaster =
      !isMaster &&
      inKind === "HLS" &&
      Boolean(inDomain) &&
      existing.some((it) => getStreamDomain(it.stream_url) === inDomain && isMasterStream(it));

    const prevSameBase = existing.find((it) => (it.base_key || getBaseUrlKey(it.stream_url)) === baseKey);
    if (
      prevSameBase &&
      prevSameBase.stream_url === incoming.stream_url &&
      prevSameBase.referer === incoming.referer &&
      prevSameBase.origin === incoming.origin &&
      prevSameBase.userAgent === incoming.userAgent &&
      prevSameBase.page_title === incoming.page_title &&
      prevSameBase.is_master === incoming.is_master &&
      prevSameBase.quality === incoming.quality &&
      prevSameBase.duration_sec === incoming.duration_sec &&
      prevSameBase.is_drm === incoming.is_drm &&
      prevSameBase.is_ad === incoming.is_ad
    ) {
      return;
    }

    const consolidated = consolidateStreamList([...existing, incoming]);
    const sorted = sortStreams(consolidated).slice(0, 30);
    await setTabStreams(tabId, sorted);

    const activeEntry = sorted.find(
      (it) =>
        (it.base_key || getBaseUrlKey(it.stream_url)) === baseKey ||
        (inDomain && getStreamDomain(it.stream_url) === inDomain && isMasterStream(it))
    ) || incoming;

    const cfg = await chrome.storage.local.get({ autoSend: false });
    if (cfg.autoSend && !activeEntry.is_ad && !suppressedByMaster) {
      const payload = await buildPayloadForTab(
        tab || { url: activeEntry.url, title: activeEntry.page_title },
        activeEntry.stream_url,
        activeEntry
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
      const streams = sortStreams(consolidateStreamList(await getTabStreams(msg.tabId)));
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
