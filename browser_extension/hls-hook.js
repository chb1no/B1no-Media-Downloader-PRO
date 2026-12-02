(() => {
  if (window.__b1noHlsHookInstalled) return;
  window.__b1noHlsHookInstalled = true;

  const emittedMeta = new Map();
  const SEGMENT_URL_RE = /(init-|fragment-|\/seg[-_]|chunk[-_]|\d{3,5}\.(ts|m4s)(\?|#|$))/i;
  const AD_URL_RE = /(?:promo|bpromo|banner|trailer|(?:^|[\/_\-.?&])ads?(?:[\/_\-.?&=0-9]|$))/i;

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

  function formatDuration(totalSeconds) {
    const sec = Math.round(Number(totalSeconds) || 0);
    if (sec <= 0) return "";
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function extractHlsMetadata(text) {
    const isMaster = /#EXT-X-STREAM-INF/i.test(text);
    let maxHeight = 0;
    const resMatches = text.matchAll(/RESOLUTION\s*=\s*\d+\s*[xX]\s*(\d+)/gi);
    for (const m of resMatches) {
      const h = parseInt(m[1], 10);
      if (h > maxHeight) maxHeight = h;
    }
    const quality = maxHeight > 0 ? `${maxHeight}p` : "";

    let totalSeconds = 0;
    const extinfMatches = text.matchAll(/#EXTINF\s*:\s*([0-9]+(?:\.[0-9]+)?)/gi);
    for (const m of extinfMatches) {
      totalSeconds += parseFloat(m[1]) || 0;
    }
    const durationSec = Math.round(totalSeconds);
    const durationText = formatDuration(durationSec);

    return { isMaster, quality, durationSec, durationText };
  }

  function detectManifestInfo(text, url) {
    if (!text || typeof text !== "string") return null;
    const cleanText = text.replace(/^\uFEFF/, "");
    const head = cleanText.slice(0, 4096);
    const trimmed = head.trimStart();
    const urlStr = url || "";
    const urlHasCenc = /cenc/i.test(urlStr);
    const isAd = AD_URL_RE.test(urlStr);

    if (trimmed.startsWith("#EXTM3U") || head.includes("#EXT-X-STREAM-INF")) {
      const meta = extractHlsMetadata(cleanText);
      return {
        streamType: "hls",
        isDrm: urlHasCenc,
        isMaster: meta.isMaster,
        quality: meta.quality,
        durationSec: meta.durationSec,
        durationText: meta.durationText,
        isAd,
      };
    }

    if ((trimmed.startsWith("<?xml") || /^<MPD[\s>]/i.test(trimmed)) && /<MPD[\s>]/i.test(head)) {
      const hasContentProtection = /ContentProtection/i.test(head);
      return {
        streamType: "dash",
        isDrm: urlHasCenc || hasContentProtection,
        isMaster: false,
        quality: "",
        durationSec: 0,
        durationText: "",
        isAd,
      };
    }
    return null;
  }

  function resolveUrl(rawUrl) {
    try {
      if (!rawUrl) return "";
      return new URL(String(rawUrl), window.location.href).href;
    } catch {
      return String(rawUrl || "");
    }
  }

  function emitStreamUrl(rawUrl, info) {
    const resolved = resolveUrl(rawUrl);
    if (!resolved || !resolved.startsWith("http")) return;
    if (SEGMENT_URL_RE.test(resolved)) return;

    const baseKey = getBaseUrlKey(resolved);
    const sig = `${info.streamType}|${info.isMaster}|${info.quality}|${info.durationSec}|${info.isDrm}`;
    if (emittedMeta.get(baseKey) === sig) return;
    emittedMeta.set(baseKey, sig);

    try {
      window.postMessage(
        {
          source: "B1NO_HLS_HOOK",
          url: resolved,
          streamType: info.streamType || "hls",
          is_drm: Boolean(info.isDrm),
          is_master: Boolean(info.isMaster),
          quality: info.quality || "",
          duration_sec: info.durationSec || 0,
          duration_text: info.durationText || "",
          is_ad: Boolean(info.isAd),
          referer: window.location.href,
          origin: window.location.origin,
          userAgent: navigator.userAgent,
        },
        "*"
      );
    } catch {
      // Ignore postMessage failure on restricted contexts
    }
  }

  async function inspectFetchResponse(response, fallbackUrl) {
    try {
      const targetUrl = response.url || fallbackUrl;
      if (!targetUrl || targetUrl.startsWith("http://127.0.0.1:17890")) return;
      if (SEGMENT_URL_RE.test(targetUrl)) return;

      const contentType = (response.headers.get("content-type") || "").toLowerCase();
      if (
        contentType.startsWith("image/") ||
        contentType.startsWith("font/") ||
        contentType === "video/mp2t" ||
        contentType === "video/mp4"
      ) {
        return;
      }

      const contentLength = Number(response.headers.get("content-length") || "0");
      if (contentLength > 5 * 1024 * 1024) return;

      const clone = response.clone();
      let fullText = "";

      if (clone.body && typeof clone.body.getReader === "function") {
        const reader = clone.body.getReader();
        const decoder = new TextDecoder("utf-8", { fatal: false });
        let bytesRead = 0;
        let checkedHeader = false;
        const maxBytes = 2 * 1024 * 1024;

        while (bytesRead < maxBytes) {
          const { done, value } = await reader.read();
          if (done || !value) break;
          fullText += decoder.decode(value, { stream: true });
          bytesRead += value.byteLength;

          if (!checkedHeader && bytesRead >= 512) {
            checkedHeader = true;
            const trimmed = fullText.replace(/^\uFEFF/, "").trimStart();
            const looksLikeManifest =
              trimmed.startsWith("#EXTM3U") ||
              fullText.includes("#EXT-X-STREAM-INF") ||
              ((trimmed.startsWith("<?xml") || /^<MPD[\s>]/i.test(trimmed)) && /<MPD[\s>]/i.test(fullText));
            if (!looksLikeManifest) {
              reader.cancel().catch(() => {});
              return;
            }
          }
        }
        fullText += decoder.decode();
      } else {
        fullText = await clone.text();
      }

      const info = detectManifestInfo(fullText, targetUrl);
      if (info) {
        emitStreamUrl(targetUrl, info);
      }
    } catch {
      // Ignore opaque / aborted fetch responses
    }
  }

  const origFetch = window.fetch;
  if (typeof origFetch === "function") {
    window.fetch = function (input, init) {
      let reqUrl = "";
      try {
        if (typeof input === "string") reqUrl = input;
        else if (input && typeof input.url === "string") reqUrl = input.url;
      } catch {}

      const promise = origFetch.apply(this, arguments);
      if (promise && typeof promise.then === "function") {
        promise.then(
          (response) => {
            if (response) {
              inspectFetchResponse(response, reqUrl);
            }
          },
          () => {}
        );
      }
      return promise;
    };
  }

  const origXhrOpen = XMLHttpRequest.prototype.open;
  const origXhrSend = XMLHttpRequest.prototype.send;

  XMLHttpRequest.prototype.open = function (method, url) {
    try {
      this.__b1noUrl = typeof url === "string" ? url : String(url || "");
    } catch {
      this.__b1noUrl = "";
    }
    return origXhrOpen.apply(this, arguments);
  };

  XMLHttpRequest.prototype.send = function () {
    this.addEventListener("load", function () {
      try {
        const targetUrl = this.responseURL || this.__b1noUrl || "";
        if (!targetUrl || targetUrl.startsWith("http://127.0.0.1:17890")) return;
        if (SEGMENT_URL_RE.test(targetUrl)) return;

        let fullText = "";
        if (this.responseType === "" || this.responseType === "text") {
          if (typeof this.responseText === "string") {
            fullText = this.responseText;
          }
        } else if (
          this.responseType === "arraybuffer" &&
          this.response instanceof ArrayBuffer &&
          this.response.byteLength > 0 &&
          this.response.byteLength <= 4 * 1024 * 1024
        ) {
          const headSlice = new Uint8Array(this.response, 0, Math.min(512, this.response.byteLength));
          const headPreview = new TextDecoder("utf-8", { fatal: false }).decode(headSlice);
          if (
            headPreview.includes("#EXTM3U") ||
            headPreview.includes("#EXT-X-STREAM-INF") ||
            headPreview.includes("<MPD")
          ) {
            fullText = new TextDecoder("utf-8", { fatal: false }).decode(new Uint8Array(this.response));
          }
        }

        const info = detectManifestInfo(fullText, targetUrl);
        if (info) {
          emitStreamUrl(targetUrl, info);
        }
      } catch {
        // Ignore cross-origin or binary XHR access errors
      }
    });
    return origXhrSend.apply(this, arguments);
  };
})();
