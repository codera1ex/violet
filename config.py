import re
from os import getenv
from urllib.parse import urlparse
from dotenv import load_dotenv

load_dotenv()

_BITRATE_RE = re.compile(r"^(64|96|128|160|192|256|320)k$")
_PROXY_SCHEMES = {"socks5", "socks5h", "http", "https"}


def _normalize_proxy_url(raw: str | None) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme.lower() in _PROXY_SCHEMES and parsed.netloc:
        return value
    return None


class Config:
    def __init__(self):
        self.API_ID = int(getenv("API_ID", 0))
        self.API_HASH = getenv("API_HASH")

        self.BOT_TOKEN = getenv("BOT_TOKEN")
        self.SQLITE_PATH = getenv("SQLITE_PATH", "downloads/cache_audio/violetmusic.db")
        self.CACHE_TTL_DAYS = max(1, int(getenv("CACHE_TTL_DAYS", 7)))

        raw_bitrate = getenv("AUDIO_BITRATE", "192k").strip().lower()
        self.AUDIO_BITRATE = raw_bitrate if _BITRATE_RE.match(raw_bitrate) else "192k"
        self.AUDIO_SAMPLE_RATE = int(getenv("AUDIO_SAMPLE_RATE", 48000))
        if self.AUDIO_SAMPLE_RATE not in (8000, 12000, 16000, 24000, 48000):
            self.AUDIO_SAMPLE_RATE = 48000
        self.AUDIO_CHANNELS = 2 if int(getenv("AUDIO_CHANNELS", 2)) >= 2 else 1
        self.AUDIO_VIBE_ENHANCE: bool = getenv("AUDIO_VIBE_ENHANCE", "True").lower() == "true"
        self.AUDIO_PEAK_PROTECT: bool = getenv("AUDIO_PEAK_PROTECT", "True").lower() == "true"
        raw_vc_quality = getenv("VC_AUDIO_QUALITY", "HIGH").strip().upper()
        self.VC_AUDIO_QUALITY = (
            raw_vc_quality if raw_vc_quality in ("STUDIO", "HIGH", "MEDIUM") else "HIGH"
        )

        self.LOGGER_ID = int(getenv("LOGGER_ID", 0))
        self.STORAGE_CHANNEL_ID = int(getenv("STORAGE_CHANNEL_ID", "0"))
        self.OWNER_ID = int(getenv("OWNER_ID", 0))
        self.OWNER_URL = getenv("OWNER_URL", "https://t.me/m/N9VGxc5OMjdl")

        self.DURATION_LIMIT = int(getenv("DURATION_LIMIT", 60)) * 60
        self.QUEUE_LIMIT = int(getenv("QUEUE_LIMIT", 20))
        self.PLAYLIST_LIMIT = int(getenv("PLAYLIST_LIMIT", 20))

        self.SESSION1 = getenv("SESSION", None)
        self.SESSION2 = getenv("SESSION2", None)
        self.SESSION3 = getenv("SESSION3", None)

        self.SUPPORT_CHANNEL = getenv("SUPPORT_CHANNEL", "https://t.me/VioletMusicUpdates")
        self.SUPPORT_CHAT = getenv("SUPPORT_CHAT", "https://t.me/VioletMusicSupport")
        self.DOWNLOAD_BOT_USERNAME = getenv("DOWNLOAD_BOT_USERNAME", "MediaSaveoBot").lstrip("@")

        self.API_URL = getenv("API_URL", None)
        self.VIDEO_API_URL = getenv("VIDEO_API_URL", None)
        self.API_KEY = getenv("API_KEY", None)
        self.YTDLP_PROXY_URL = _normalize_proxy_url(getenv("YTDLP_PROXY_URL"))

        self.AUTO_LEAVE: bool = getenv("AUTO_LEAVE", "False").lower() == "true"
        self.AUTO_END: bool = getenv("AUTO_END", "True").lower() == "true"
        self.VC_IDLE_GRACE: int = max(15, int(getenv("VC_IDLE_GRACE", 60)))
        self.VC_MUTE_LEAVE_SECONDS: int = max(15, int(getenv("VC_MUTE_LEAVE_SECONDS", 150)))
        self.ASSISTANT_LEAVE_INACTIVE_SECONDS: int = max(
            60, int(getenv("ASSISTANT_LEAVE_INACTIVE_SECONDS", 1800))
        )
        self.AUTOPLAY_DEFAULT: bool = getenv("AUTOPLAY_DEFAULT", "True").lower() == "true"
        self.AUTOPLAY_MAX_CONSECUTIVE: int = max(1, int(getenv("AUTOPLAY_MAX_CONSECUTIVE", 15)))
        self.PREFETCH_ENABLED: bool = getenv("PREFETCH_ENABLED", "True").lower() == "true"

        self.THUMB_GEN: bool = getenv("THUMB_GEN", "True").lower() == "true"
        self.VIDEO_PLAY: bool = getenv("VIDEO_PLAY", "True").lower() == "true"

        self.LANG_CODE = getenv("LANG_CODE", "en")

        self.COOKIES_URL = [
            url.strip() for url in getenv("COOKIES_URL", "").split()
            if url.strip() and "batbin.me" in url
        ]
        self.DEFAULT_THUMB = getenv("DEFAULT_THUMB", None)
        self.START_BANNER_PATH = "assets/start_banner.png"
        self.START_IMG_URL = (getenv("START_IMG_URL") or getenv("START_IMG") or "").strip() or None
        self.START_IMG = self.START_IMG_URL or self.START_BANNER_PATH
        self.PING_IMG = getenv("PING_IMG", self.START_IMG)

    def get_storage_chat_id(self) -> int:
        if self.STORAGE_CHANNEL_ID != 0:
            return self.STORAGE_CHANNEL_ID
        return self.LOGGER_ID or getattr(self, "LOG_GROUP_ID", 0)

    def check(self):
        missing = [
            var
            for var in ["API_ID", "API_HASH", "BOT_TOKEN", "LOGGER_ID", "OWNER_ID", "SESSION1"]
            if not getattr(self, var)
        ]
        if missing:
            raise SystemExit(f"Missing required environment variables: {', '.join(missing)}")
