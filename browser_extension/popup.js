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
  const isMaster = !isAd && !isDrm && (Boolean(item.is_master) || /master\.(txt|m3u8)|index\.m3u8/i.test(sUrl));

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

function renderStreams(streams) {
  cachedStreams = Array.isArray(streams) ? streams : [];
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
