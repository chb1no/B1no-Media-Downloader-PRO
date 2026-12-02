from dataclasses import dataclass
from typing import Dict
from urllib.parse import urlparse


@dataclass(frozen=True)
class DomainRule:
    patterns: tuple[str, ...]
    user_agent: str
    default_referer: str = ""
    extra_headers: tuple[tuple[str, str], ...] = ()
    concurrent_fragments: int = 4
    retries: int = 10
    fragment_retries: int = 10


class NexonicProfileManager:
    """Selects optimal HTTP headers, concurrency, and retry profiles by domain and stream type."""

    DEFAULT_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    HLS_CONCURRENT_FRAGMENTS = 8
    DASH_CONCURRENT_FRAGMENTS = 4
    DEFAULT_RETRIES = 10
    DEFAULT_FRAGMENT_RETRIES = 10

    DOMAIN_RULES: tuple[DomainRule, ...] = (
        DomainRule(
            patterns=("lolokino.", "wowkino.", "estream.", "highstream.", "streamtunnel.", "abyssplayer."),
            user_agent=DEFAULT_UA,
            concurrent_fragments=8,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("youtube.com", "youtu.be", "googlevideo.com"),
            user_agent=DEFAULT_UA,
            default_referer="https://www.youtube.com/",
            concurrent_fragments=4,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("tiktok.com", "tiktokcdn", "byteoversea."),
            user_agent=DEFAULT_UA,
            default_referer="https://www.tiktok.com/",
            concurrent_fragments=4,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("facebook.com", "fb.watch", "fbcdn.net"),
            user_agent=DEFAULT_UA,
            default_referer="https://www.facebook.com/",
            concurrent_fragments=4,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("instagram.com", "cdninstagram.com"),
            user_agent=DEFAULT_UA,
            default_referer="https://www.instagram.com/",
            concurrent_fragments=4,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("twitter.com", "x.com", "twimg.com"),
            user_agent=DEFAULT_UA,
            default_referer="https://x.com/",
            concurrent_fragments=6,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("vimeo.com", "vimeocdn.com"),
            user_agent=DEFAULT_UA,
            default_referer="https://vimeo.com/",
            concurrent_fragments=8,
            retries=10,
            fragment_retries=10,
        ),
        DomainRule(
            patterns=("twitch.tv", "ttvnw.net"),
            user_agent=DEFAULT_UA,
            default_referer="https://www.twitch.tv/",
            concurrent_fragments=8,
            retries=10,
            fragment_retries=10,
        ),
    )

    @classmethod
    def is_dash_stream(cls, url: str, detected_by: str = "") -> bool:
        u = (url or "").strip().lower()
        d = (detected_by or "").strip().lower()
        return (
            ".mpd" in u
            or "manifest.mpd" in u
            or "#ext=.mpd" in u
            or "mpegdash" in d
            or "dash+xml" in d
        )

    @classmethod
    def is_hls_stream(cls, url: str, detected_by: str = "") -> bool:
        if cls.is_dash_stream(url, detected_by):
            return False
        u = (url or "").strip().lower()
        d = (detected_by or "").strip().lower()
        if "mpegurl" in d or "hls-hook" in d:
            return True
        parsed = urlparse(u)
        path = parsed.path or ""
        return (
            ".m3u8" in u
            or "#ext=.m3u8" in u
            or "/hls/" in path
            or path.endswith(("master.txt", "index.txt", "playlist.txt"))
            or "/m3u8/" in path
            or "/manifest/" in path
            or "/playlist/" in path
        )

    @classmethod
    def _match_domain_rule(cls, host: str, referer_host: str) -> DomainRule | None:
        combined = f"{host} {referer_host}".lower()
        for rule in cls.DOMAIN_RULES:
            if any(pat in combined for pat in rule.patterns):
                return rule
        return None

    @classmethod
    def get_profile(
        cls,
        url: str,
        referer: str = "",
        cookies: str = "",
        detected_by: str = "",
        origin: str = "",
        user_agent: str = "",
    ) -> dict:
        clean_url = (url or "").strip()
        parsed_url = urlparse(clean_url)
        scheme = parsed_url.scheme or "https"
        host = (parsed_url.netloc or "").lower()

        clean_referer = (referer or "").strip()
        parsed_ref = urlparse(clean_referer) if clean_referer else None
        ref_host = (parsed_ref.netloc or "").lower() if parsed_ref else ""

        rule = cls._match_domain_rule(host, ref_host)
        is_hls = cls.is_hls_stream(clean_url, detected_by)
        is_dash = cls.is_dash_stream(clean_url, detected_by)

        resolved_referer = clean_referer or (rule.default_referer if rule and rule.default_referer else "")
        if not resolved_referer and host:
            resolved_referer = f"{scheme}://{host}/"

        resolved_origin = (origin or "").strip()
        if not resolved_origin:
            if resolved_referer:
                rp = urlparse(resolved_referer)
                if rp.scheme and rp.netloc:
                    resolved_origin = f"{rp.scheme}://{rp.netloc}"
            elif host:
                resolved_origin = f"{scheme}://{host}"

        resolved_ua = (user_agent or "").strip() or (rule.user_agent if rule else cls.DEFAULT_UA)

        headers: Dict[str, str] = {
            "User-Agent": resolved_ua,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if resolved_referer:
            headers["Referer"] = resolved_referer
        if resolved_origin:
            headers["Origin"] = resolved_origin
        if rule and rule.extra_headers:
            for k, v in rule.extra_headers:
                headers[k] = v
        if cookies and cookies.strip():
            headers["Cookie"] = cookies.strip()

        if is_hls:
            concurrent = cls.HLS_CONCURRENT_FRAGMENTS
        elif is_dash:
            concurrent = cls.DASH_CONCURRENT_FRAGMENTS
        elif rule:
            concurrent = rule.concurrent_fragments
        else:
            concurrent = 1

        profile: dict = {
            "http_headers": headers,
            "concurrent_fragment_downloads": concurrent,
            "retries": rule.retries if rule else cls.DEFAULT_RETRIES,
            "fragment_retries": rule.fragment_retries if rule else cls.DEFAULT_FRAGMENT_RETRIES,
            "is_hls": is_hls,
            "is_dash": is_dash,
        }
        if is_hls:
            profile["hls_prefer_native"] = True
            profile["hls_use_mpegts"] = False
        return profile

    @classmethod
    def apply_to_opts(
        cls,
        opts: dict,
        url: str,
        referer: str = "",
        cookies: str = "",
        detected_by: str = "",
        origin: str = "",
        user_agent: str = "",
    ) -> dict:
        profile = cls.get_profile(
            url,
            referer=referer,
            cookies=cookies,
            detected_by=detected_by,
            origin=origin,
            user_agent=user_agent,
        )

        merged_headers = dict(opts.get("http_headers") or {})
        merged_headers.update(profile["http_headers"])
        opts["http_headers"] = merged_headers

        opts["concurrent_fragment_downloads"] = profile["concurrent_fragment_downloads"]
        opts["retries"] = profile["retries"]
        opts["fragment_retries"] = profile["fragment_retries"]

        if profile.get("is_hls"):
            opts["hls_prefer_native"] = profile["hls_prefer_native"]
            opts["hls_use_mpegts"] = profile["hls_use_mpegts"]

        return opts
