"""What is already on the YouTube channel.

The database only knows what this automation uploaded. On 12 Sep 2026 @__muk's
channel held 748 videos while the database knew about 225 — everything else had
arrived some other way, so its TikTok source looked new and went up a second
time. No amount of tightening the database rule can see those.

So before uploading, ask the channel itself. The channel's own listing is
public, so this needs no credentials; yt-dlp is already a dependency.

The listing is cached per channel and refreshed when it is older than
CACHE_TTL_HOURS, which keeps a daily run to one fetch.
"""

import json
import logging
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Set

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent
CACHE_DIR = PROJECT_ROOT / "data"
CACHE_TTL_HOURS = 6
FETCH_TIMEOUT_S = 900


def normalise(title: str) -> str:
    """Compare titles the way a person would: same characters, same spacing."""
    t = unicodedata.normalize("NFKC", title or "").strip().lower()
    return re.sub(r"\s+", " ", t)


def _run_ytdlp(url: str, template: str) -> list:
    """yt-dlp is a pip dependency, so run it as a module — the console script is
    not guaranteed to be on PATH inside a CI runner."""
    args = ["--flat-playlist", "--no-warnings", "--ignore-errors", "--print", template, url]
    for cmd in ([sys.executable, "-m", "yt_dlp"], ["yt-dlp"]):
        try:
            out = subprocess.run(cmd + args, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace",
                                 timeout=FETCH_TIMEOUT_S)
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
            logger.warning("yt-dlp failed for %s: %s", url, exc)
            continue
        lines = [line for line in (out.stdout or "").splitlines() if line.strip()]
        if lines:
            return lines
    return []


def _cache_file(channel_id: str) -> Path:
    return CACHE_DIR / f"{channel_id}_yt_titles.json"


def resolve_youtube_channel(any_video_id: str) -> Optional[str]:
    lines = _run_ytdlp(f"https://youtu.be/{any_video_id}", "%(channel_id)s")
    return lines[0].strip() if lines else None


def load_index(channel_id: str, youtube_channel: Optional[str],
               force_refresh: bool = False) -> Optional[Set[str]]:
    """Normalised titles of everything on the channel, or None if unknown.

    None means "could not find out" — the caller decides what to do with that
    rather than being handed an empty set that looks like an empty channel.
    """
    cache = _cache_file(channel_id)
    cached = None
    if cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cached = None

    fresh_enough = (cached and not force_refresh
                    and (time.time() - cached.get("fetched_at", 0)) < CACHE_TTL_HOURS * 3600)
    if fresh_enough:
        return set(cached.get("titles", []))

    if not youtube_channel and cached:
        youtube_channel = cached.get("youtube_channel")
    if not youtube_channel:
        logger.warning("[%s] no YouTube channel id — cannot check the channel", channel_id)
        return set(cached["titles"]) if cached else None

    titles = set()
    for tab in ("videos", "shorts"):
        for line in _run_ytdlp(f"https://www.youtube.com/channel/{youtube_channel}/{tab}",
                               "%(title)s"):
            key = normalise(line)
            if key:
                titles.add(key)

    if not titles:
        # A fetch that returns nothing is a failure, not an empty channel —
        # keep whatever we knew before rather than forgetting it.
        logger.warning("[%s] channel listing came back empty; keeping the cached one", channel_id)
        return set(cached["titles"]) if cached else None

    CACHE_DIR.mkdir(exist_ok=True)
    cache.write_text(json.dumps({
        "youtube_channel": youtube_channel,
        "fetched_at": int(time.time()),
        "titles": sorted(titles),
    }, ensure_ascii=False), encoding="utf-8")
    logger.info("[%s] channel listing: %d titles already uploaded", channel_id, len(titles))
    return titles


def recent_longs(youtube_channel: Optional[str], newest: int = 15, min_seconds: int = 180) -> Optional[list]:
    """The newest long videos YouTube itself shows: [{id, title, seconds, published}], or None if it cannot be asked.

    Titles cannot catch a double here, because Claude writes a new title every time. Time and length can."""
    key = os.environ.get("YT_API_KEY")
    if not key or not youtube_channel:
        return None
    api = "https://www.googleapis.com/youtube/v3/"
    try:
        def get(what, **q):
            with urllib.request.urlopen(f"{api}{what}?{urllib.parse.urlencode({**q, 'key': key})}", timeout=30) as r:
                return json.load(r)
        ids = [i["contentDetails"]["videoId"] for i in
               get("playlistItems", part="contentDetails", playlistId="UU" + youtube_channel[2:], maxResults=min(50, newest * 3))["items"]]
        rows = get("videos", part="snippet,contentDetails", id=",".join(ids))["items"] if ids else []
    except Exception as exc:                        # never print the address: it holds the key
        logger.warning("YouTube could not be asked for the newest uploads (%s)", type(exc).__name__)
        return None
    out = []
    for v in rows:
        m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", v["contentDetails"]["duration"])
        sec = sum(int(a or 0) * f for a, f in zip(m.groups(), (86400, 3600, 60, 1)))
        # length 0 = still processing: a long video that went up a moment ago looks like this
        if sec >= min_seconds or sec == 0:
            out.append({"id": v["id"], "title": v["snippet"]["title"], "seconds": sec,
                        "published": datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))})
    return out[:newest]


def long_since(rows: Optional[list], hours: float, now: Optional[datetime] = None) -> Optional[dict]:
    """The long video that went up in the last `hours`, if there is one."""
    now = now or datetime.now(timezone.utc)
    return next((r for r in rows or [] if (now - r["published"]).total_seconds() < hours * 3600), None)


_STOCK = set("a an the in on at my i me it is was be to of and or for with day life vlog grwm come get ready alabama bama college shorts".split())


def twin(rows: Optional[list], seconds: float, title: str) -> Optional[dict]:
    """A video on the channel with the same length AND the same story in its title: the same clip under a new name."""
    words = lambda t: {w for w in re.findall(r"[a-z0-9']+", normalise(t)) if w not in _STOCK}
    a = words(title)
    for r in rows or []:
        b = words(r["title"])
        if abs(r["seconds"] - seconds) <= 2 and a and b and len(a & b) / min(len(a), len(b)) >= .5:
            return r
    return None


def remember(channel_id: str, title: str) -> None:
    """Add a title we have just uploaded, so the same run cannot repeat it."""
    cache = _cache_file(channel_id)
    if not cache.exists():
        return
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    key = normalise(title)
    if key and key not in data.get("titles", []):
        data.setdefault("titles", []).append(key)
        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
