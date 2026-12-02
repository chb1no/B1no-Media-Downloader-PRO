const bridgeBadge = document.getElementById("bridgeBadge");
const tabTitleEl = document.getElementById("tabTitle");
const tabUrlEl = document.getElementById("tabUrl");
const btnSendPage = document.getElementById("btnSendPage");
const chkAutoSend = document.getElementById("chkAutoSend");
const chkHideAds = document.getElementById("chkHideAds");
const btnClear = document.getElementById("btnClear");
const streamsHeader = document.getElementById("streamsHeader");
const streamList = document.getElementById("streamList");
const statusMsg = document.getElementById("statusMsg");

let activeTab = null;
let cachedStreams = [];

function setStatus(text, isError = false) {
  statusMsg.textContent = text;
  statusMsg.className = isError ? "status err" : "status";
}

async function checkBridge() {
  const res = await chrome.runtime.sendMessage({ type: "CHECK_BRIDGE" });
  if (res?.ok) {
    bridgeBadge.textContent = "127.0.0.1:17890";
    bridgeBadge.className = "badge ok";
  } else {
    bridgeBadge.textContent = "App Offline";
    bridgeBadge.className = "badge err";
  }
}

function buildTagInfo(item) {
  const sUrl = (item.stream_url || "").toLowerCase();
  const isAd = Boolean(item.is_ad || item.is_promo);
  const isDrm = Boolean(item.is_drm);
  const isMaster = !isAd && !isDrm && (Boolean(item.is_master) || /(?:^|\/)master\.(txt|m3u8)(\?|#|$)/i.test(sUrl));

  if (isAd) {
    return { text: "PROMO / AD", cls: "stream-tag ad", rowCls: "stream-item is-ad" };
  }
  if (isDrm) {
    return { text: "DRM", cls: "stream-tag drm", rowCls: "stream-item" };
  }
  if (isMaster) {
    const parts = ["HLS MASTER"];
    if (item.quality) parts.push(item.quality);
    if (item.duration_text) parts.push(item.duration_text);
    return { text: parts.join(" • "), cls: "stream-tag master", rowCls: "stream-item is-master" };
  }
  if (sUrl.includes(".mpd") || (item.detected_by || "").includes("mpegdash")) {
    return { text: "DASH", cls: "stream-tag", rowCls: "stream-item" };
  }
  if (sUrl.includes(".m3u8") || sUrl.includes("/hls/") || (item.detected_by || "").includes("hls")) {
    const parts = ["HLS"];
    if (item.duration_text) parts.push(item.duration_text);
    return { text: parts.join(" • "), cls: "stream-tag", rowCls: "stream-item" };
  }
  return { text: "MEDIA", cls: "stream-tag", rowCls: "stream-item" };
}

function getPopupBaseUrl(rawUrl) {
  return String(rawUrl || "").split(/[?#]/)[0];
}

function getPopupDomain(rawUrl) {
  try {
    return new URL(String(rawUrl)).hostname.toLowerCase().replace(/^www\./, "");
  } catch {
    return "";
  }
}

function isPopupMaster(item) {
  if (!item || item.is_ad || item.is_promo || item.is_drm) return false;
  const s = (item.stream_url || "").toLowerCase();
  return Boolean(item.is_master) || /(?:^|\/)master\.(txt|m3u8)(\?|#|$)/i.test(s);
}

function getPopupStreamKind(item) {
  const s = (item?.stream_url || "").toLowerCase();
  const by = (item?.detected_by || "").toLowerCase();
  if (item?.is_ad || item?.is_promo) return "AD";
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

function hasSamePopupDuration(a, b) {
  const da = Number(a?.duration_sec) || 0;
  const db = Number(b?.duration_sec) || 0;
  if (da > 0 && db > 0 && da === db) return true;
  const ta = (a?.duration_text || "").trim();
  const tb = (b?.duration_text || "").trim();
  return Boolean(ta && tb && ta === tb);
}

function mergePopupItems(prev, item, preferItemUrl = true) {
  const nonEmpty = Object.fromEntries(
    Object.entries(item).filter(([, v]) => v !== "" && v !== undefined && v !== null && v !== false && v !== 0)
  );
  if (!preferItemUrl) {
    return {
      ...item,
      ...prev,
      duration_sec: Math.max(Number(prev.duration_sec) || 0, Number(item.duration_sec) || 0),
      duration_text: prev.duration_text || item.duration_text || "",
      referer: prev.referer || item.referer || "",
      origin: prev.origin || item.origin || "",
      userAgent: prev.userAgent || item.userAgent || "",
      page_title: prev.page_title || item.page_title || "",
      is_master: Boolean(prev.is_master) || Boolean(item.is_master),
      is_drm: Boolean(prev.is_drm) || Boolean(item.is_drm),
      is_ad: Boolean(prev.is_ad) || Boolean(item.is_ad),
    };
  }
  return {
    ...prev,
    ...nonEmpty,
    base_key: item.base_key || getPopupBaseUrl(item.stream_url) || prev.base_key || "",
    is_master: Boolean(prev.is_master) || Boolean(item.is_master),
    is_drm: Boolean(prev.is_drm) || Boolean(item.is_drm),
    is_ad: Boolean(prev.is_ad) || Boolean(item.is_ad),
    duration_sec: Math.max(Number(prev.duration_sec) || 0, Number(item.duration_sec) || 0),
    duration_text: prev.duration_text || item.duration_text || "",
  };
}

function popupStreamRank(item) {
  if (item.is_ad || item.is_promo) return 4;
  if (item.is_drm) return 3;
  if (isPopupMaster(item)) return 0;
  if (/index\.m3u8/i.test((item.stream_url || "").toLowerCase())) return 1;
  return 2;
}

function deduplicateStreams(streams) {
  const out = [];
  for (const rawItem of streams) {
    const rawUrl = rawItem?.stream_url || "";
    const baseUrl = getPopupBaseUrl(rawUrl) || rawItem?.base_key || "";
    if (!rawUrl && !baseUrl) continue;
    const item = { ...rawItem, base_key: baseUrl };
    const domain = getPopupDomain(rawUrl);
    const kind = getPopupStreamKind(item);
    const itemIsMaster = isPopupMaster(item);

    const baseIdx = out.findIndex((ex) => (getPopupBaseUrl(ex.stream_url) || ex.base_key || "") === baseUrl);
    if (baseIdx >= 0) {
      out[baseIdx] = mergePopupItems(out[baseIdx], item, true);
      continue;
    }

    if (!itemIsMaster && kind === "HLS" && domain) {
      const masterIdx = out.findIndex((ex) => getPopupDomain(ex.stream_url) === domain && isPopupMaster(ex));
      if (masterIdx >= 0) {
        out[masterIdx] = mergePopupItems(out[masterIdx], item, false);
        continue;
      }
    }

    if (domain && kind !== "AD" && kind !== "DRM") {
      const sameDurIdx = out.findIndex(
        (ex) => getPopupDomain(ex.stream_url) === domain && getPopupStreamKind(ex) === kind && hasSamePopupDuration(ex, item)
      );
      if (sameDurIdx >= 0) {
        const keepPrevUrl = isPopupMaster(out[sameDurIdx]) && !itemIsMaster;
        out[sameDurIdx] = mergePopupItems(out[sameDurIdx], item, !keepPrevUrl);
        continue;
      }
    }

    let merged = item;
    if (itemIsMaster && domain) {
      for (let i = out.length - 1; i >= 0; i--) {
        if (getPopupDomain(out[i].stream_url) === domain && getPopupStreamKind(out[i]) === "HLS" && !isPopupMaster(out[i])) {
          merged = mergePopupItems(out[i], merged, true);
          out.splice(i, 1);
        }
      }
    }
    out.push(merged);
  }
  return out.sort((a, b) => {
    const ra = popupStreamRank(a);
    const rb = popupStreamRank(b);
    if (ra !== rb) return ra - rb;
    return (Number(b.duration_sec) || 0) - (Number(a.duration_sec) || 0);
  });
}

function renderStreams(streams) {
  cachedStreams = deduplicateStreams(Array.isArray(streams) ? streams : []);
  const hideAds = Boolean(chkHideAds?.checked);
  const visible = hideAds ? cachedStreams.filter((it) => !(it.is_ad || it.is_promo)) : cachedStreams;

  streamsHeader.textContent = `DETECTED STREAMS (${visible.length})`;
  streamList.innerHTML = "";

  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "Play a video on this page to detect .m3u8, .mpd, or .mp4 streams.";
    streamList.appendChild(empty);
    return;
  }

  for (const item of visible) {
    const tagInfo = buildTagInfo(item);
    const row = document.createElement("div");
    row.className = tagInfo.rowCls;

    const infoCol = document.createElement("div");
    infoCol.className = "stream-info";

    const tagEl = document.createElement("span");
    tagEl.className = tagInfo.cls;
    tagEl.textContent = tagInfo.text;

    const urlDiv = document.createElement("div");
    urlDiv.className = "stream-url";
    const sUrl = item.stream_url || "";
    urlDiv.textContent = sUrl.length > 86 ? sUrl.slice(0, 83) + "..." : sUrl;
    urlDiv.title = sUrl;

    infoCol.appendChild(tagEl);
    infoCol.appendChild(urlDiv);

    const btnSend = document.createElement("button");
    btnSend.className = "primary";
    btnSend.textContent = item.is_drm ? "DRM" : "Send";
    btnSend.addEventListener("click", async () => {
      const resp = await chrome.runtime.sendMessage({
        type: "SEND_CAPTURE",
        tab: activeTab,
        stream_url: sUrl,
        page_title: item.page_title || activeTab?.title || "",
        referer: item.referer || activeTab?.url || "",
        origin: item.origin || "",
        userAgent: item.userAgent || navigator.userAgent,
        detected_by: item.detected_by || "",
        is_drm: Boolean(item.is_drm),
        is_master: Boolean(item.is_master),
        quality: item.quality || "",
        duration_sec: Number(item.duration_sec) || 0,
        duration_text: item.duration_text || "",
        is_ad: Boolean(item.is_ad || item.is_promo),
      });
      if (resp?.ok) {
        setStatus("Stream sent to B1no Media Downloader PRO.");
      } else {
        setStatus(resp?.error || "Open B1no Media Downloader PRO first.", true);
      }
    });

    row.appendChild(infoCol);
    row.appendChild(btnSend);
    streamList.appendChild(row);
  }
}

async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  tabTitleEl.textContent = activeTab?.title || "Active Tab";
  tabUrlEl.textContent = activeTab?.url || "—";

  await checkBridge();

  if (activeTab?.id != null) {
    const res = await chrome.runtime.sendMessage({
      type: "GET_TAB_STREAMS",
      tabId: activeTab.id,
    });
    chkAutoSend.checked = Boolean(res?.autoSend);
    if (chkHideAds) chkHideAds.checked = Boolean(res?.hideAds);
    renderStreams(res?.streams || []);
  }
}

btnSendPage.addEventListener("click", async () => {
  let pageOrigin = "";
  try {
    if (activeTab?.url) pageOrigin = new URL(activeTab.url).origin;
  } catch {}
  const resp = await chrome.runtime.sendMessage({
    type: "SEND_CAPTURE",
    tab: activeTab,
    stream_url: "",
    page_title: activeTab?.title || "",
    referer: activeTab?.url || "",
    origin: pageOrigin,
    userAgent: navigator.userAgent,
  });
  if (resp?.ok) {
    setStatus("Page URL sent to B1no Media Downloader PRO.");
  } else {
    setStatus(resp?.error || "Open B1no Media Downloader PRO first.", true);
  }
});

chkAutoSend.addEventListener("change", async () => {
  await chrome.runtime.sendMessage({
    type: "SET_AUTO_SEND",
    autoSend: chkAutoSend.checked,
  });
  setStatus(chkAutoSend.checked ? "Auto-send enabled." : "Auto-send disabled.");
});

if (chkHideAds) {
  chkHideAds.addEventListener("change", async () => {
    await chrome.runtime.sendMessage({
      type: "SET_HIDE_ADS",
      hideAds: chkHideAds.checked,
    });
    renderStreams(cachedStreams);
  });
}

btnClear.addEventListener("click", async () => {
  if (activeTab?.id == null) return;
  await chrome.runtime.sendMessage({
    type: "CLEAR_TAB_STREAMS",
    tabId: activeTab.id,
  });
  renderStreams([]);
  setStatus("Cleared detected streams for this tab.");
});

init();
