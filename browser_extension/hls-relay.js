(() => {
  if (window.__b1noHlsRelayInstalled) return;
  window.__b1noHlsRelayInstalled = true;

  window.addEventListener("message", (event) => {
    try {
      if (event.source !== window) return;
      const data = event.data;
      if (!data || data.source !== "B1NO_HLS_HOOK") return;
      if (typeof data.url !== "string" || !data.url.startsWith("http")) return;

      chrome.runtime.sendMessage(
        {
          type: "HLS_HOOK_DETECTED",
          url: data.url,
          streamType: typeof data.streamType === "string" ? data.streamType : "hls",
          is_drm: Boolean(data.is_drm),
          is_master: Boolean(data.is_master),
          quality: typeof data.quality === "string" ? data.quality : "",
          duration_sec: Number(data.duration_sec) || 0,
          duration_text: typeof data.duration_text === "string" ? data.duration_text : "",
          is_ad: Boolean(data.is_ad),
          referer: typeof data.referer === "string" ? data.referer : window.location.href,
          origin: typeof data.origin === "string" ? data.origin : window.location.origin,
          userAgent: typeof data.userAgent === "string" ? data.userAgent : navigator.userAgent,
        },
        () => {
          // Consume chrome.runtime.lastError silently if extension reloaded
          void chrome.runtime.lastError;
        }
      );
    } catch {
      // Ignore invalidated extension context errors
    }
  });
})();
