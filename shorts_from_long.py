"""Shorts cut from the creator's OWN long vlogs on the channel (Brenda Oliveira, owner 18 Dec 2026:
"2 shorts daily ... hook strong, short, proper payoff, relatable"), cloud version of the manual
brenda-shorts tasks. Owner rule: the AI here is the Claude SUBSCRIPTION only, never the API key
(the workflow step gets no ANTHROPIC_API_KEY and sets CLAUDE_VIA=subscription).

  python shorts_from_long.py --channel channel_6 --slot 1 [--dry-run] [--src <tiktok id>]

1. Sources = the channel's long uploads (data/shorts_sources.json seed + every long upload in the DB),
   only public ones. Slot 1 tries the 3 newest long videos first, slot 2 an evergreen one; a source is
   used at most once per 3 days and the 2 Shorts of a day come from different sources.
2. Word timestamps (src/transcribe.py, cached in data/words).
3. Claude reads the timed transcript and picks ONE story moment (cuts on word edges, hook, title,
   description) - or says the video has none (next source).
4. src/vshort.py renders it (1080x1920, hook + captions, jump-cuts, 1.05x).
5. Claude checks a frame strip of the result (text never on her face, readable, safe zone, her own
   TikTok text not clashing) and the spoken words (story makes sense alone, ends on the payoff).
6. Upload as a public Short (not for kids); description = her line + hashtags, no links (owner 19 Dec).
Ledger: data/shorts_used.json (never the same range +-30 s of a source, never a repeated hook/title).
"""
import argparse
import base64
import json
import logging
import os
import random
import sqlite3
import sys
import tempfile
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from src import claude_call, transcribe, vshort  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("shorts")
SOURCES = ROOT / "data" / "shorts_sources.json"
LEDGER = ROOT / "data" / "shorts_used.json"
PASSED = ROOT / "data" / "shorts_passed.json"
OUT = ROOT / "out_shorts"

PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["usable", "why", "story", "cuts", "hook", "title", "description", "hashtags", "slug"],
    "properties": {
        "usable": {"type": "boolean"},
        "why": {"type": "string"},
        "story": {"type": "string"},
        "cuts": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
        "hook": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "hashtags": {"type": "string"},
        "slug": {"type": "string"},
    },
}

PLAN_SYSTEM = """You cut YouTube Shorts from a US college girl's own long vertical vlogs (Brenda Oliveira,
University of Alabama: classes, finals, sorority, gamedays, nights out, GRWM, travel, home in Connecticut).
You get the vlog's timed transcript: each line is [start-end] in seconds, then her words.

Pick ONE moment that works as a Short on its own (niche study: top US college-vlog Shorts, median ~59 s;
winners are ONE specific moment or story):
- GOOD: a specific mishap or story with a payoff (laptop died before a test, fell asleep at the wrong
  gate, phone in the laundry basket, a lady yelled "Yankee"), relatable college pain (2 finals 30 min
  apart, class canceled and nobody said), culture shock, a funny confession or reaction, a sweet family
  payoff (mom hid her own birthday).
- SKIP: plain makeup/outfit steps, filler, sponsor/brand talk, alcohol/bar focus, insults about states,
  weight, looks or groups, her little sister (a minor) as the focus, heavy swearing, anything that needs
  the full vlog to make sense. If the vlog has no such moment, set usable false (why = reason).
- STRUCTURE: the first cut starts EXACTLY on the first word of a line that states the topic/hook (she
  must be speaking within the first second); setup -> payoff -> end right on the payoff (+ a short
  natural close). Several cuts from this same video in time order are fine (drop filler between them).
  Each cut starts at the start time of a word and ends at the end time of a word (use the transcript's
  numbers). Total length = what the story needs, usually 25-60 s, never over 75 s, never under 15 s.
- Never reuse a range listed as already used for this video (keep 30 s away from it).
- hook: 2 lines shown at the top for the first 4 s: line 1 = WHITE CAPS teaser, <= 20 characters;
  line 2 = a lowercase detail in *asterisks*, <= 28 characters including the asterisks. It teases the
  payoff and never spoils it. Never repeat or closely copy a hook already used.
- title (her voice, first person, every fact true to the clip): one curiosity line + 1 emoji + 2 hashtags
  + #shorts, <= 100 characters in all, e.g. 'A lady yelled "Yankee" at my friend like it was a slur 😭
  #alabama #collegelife #shorts'. Never repeat an earlier title's wording.
- description: 1-2 short lines in her voice (true to the clip), no hashtags, no links.
- hashtags: 5 hashtags in one line, e.g. "#collegelife #alabama #rolltide #dayinmylife #shorts".
- story: one sentence: what happens in the Short. slug: 2-4 lowercase words joined by _."""

CHECK_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["ok", "problems", "caps_from", "hook_y", "cap_y"],
    "properties": {
        "ok": {"type": "boolean"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "caps_from": {"type": "number"},
        "hook_y": {"type": "integer"},
        "cap_y": {"type": "integer"},
    },
}

CHECK_SYSTEM = """You check a finished YouTube Short (1080x1920) before it is published. You get a strip of
frames sampled evenly through it, a strip of its first 6 seconds, the words spoken in it, the hook text and
the title. Our text: the hook (white caps + pink *italic* line) at the top for the first ~4 s, at y=hook_y
px; 1-3 word white captions at y=cap_y px. Check:
1) our text never covers her face (eyes, mouth) in any frame; 2) it is readable and inside the Shorts safe
zone (below 16% from the top, above 22% from the bottom); 3) her OWN TikTok on-screen text (if any, usually
in the first seconds) does not clash with our captions - if it does, caps_from = the second it disappears
(else 0); 4) the spoken words make sense alone: no clipped first or last word, a clear setup and payoff,
it ends on the payoff; 5) the title is true to the clip.
ok = true only if all pass after the fixes you give. hook_y (200-520) and cap_y (1150-1450): keep 330 and
1330 unless the text sits on her face; then move it to where her face is not (keep it in the safe zone).
problems = short notes, [] if none."""


def today():
    # the owner's day (PKT): slot 1 = 21:00 PKT, slot 2 = 00:30 PKT, as in the manual ledger
    return datetime.now(timezone(timedelta(hours=5))).date()


def load(p, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def channel_cfg(cid):
    cfg = yaml.safe_load((ROOT / "channels.yaml").read_text(encoding="utf-8-sig"))
    return next(c for c in cfg["channels"] if c["id"] == cid)


def db(cid):
    con = sqlite3.connect(str(ROOT / "data" / f"{cid}.db"))
    con.row_factory = sqlite3.Row
    return con


def sources(cid, con):
    """{tiktok id: {"yt", "title", "live"}} = seed file + every long upload in the DB; only public ones."""
    src = load(SOURCES, {})
    try:
        rows = con.execute("SELECT p.tiktok_video_id t, p.youtube_video_id y, COALESCE(m.title, p.tiktok_title) n "
                           "FROM posted_videos p LEFT JOIN ai_metadata m ON m.tiktok_video_id=p.tiktok_video_id "
                           "AND m.channel_id=p.channel_id WHERE p.channel_id=? AND p.status='uploaded' "
                           "AND p.format_type='longform' AND p.youtube_video_id IS NOT NULL "
                           "AND p.youtube_video_id NOT LIKE 'already%'", (cid,)).fetchall()
    except sqlite3.OperationalError:
        rows = con.execute("SELECT tiktok_video_id t, youtube_video_id y, tiktok_title n FROM posted_videos "
                           "WHERE channel_id=? AND status='uploaded' AND format_type='longform' "
                           "AND youtube_video_id IS NOT NULL", (cid,)).fetchall()
    for r in rows:
        src.setdefault(str(r["t"]), {"yt": r["y"], "title": r["n"] or "", "live": True})
    key = os.environ.get("YT_API_KEY")
    if key:   # drop long videos that are no longer public
        ids = [v["yt"] for v in src.values()]
        public = set()
        for i in range(0, len(ids), 50):
            url = ("https://www.googleapis.com/youtube/v3/videos?part=status&id=" + ",".join(ids[i:i + 50])
                   + "&key=" + key)
            for it in json.load(urllib.request.urlopen(url, timeout=30))["items"]:
                if it["status"]["privacyStatus"] == "public" and it["status"]["uploadStatus"] == "processed":
                    public.add(it["id"])
        for v in src.values():
            v["live"] = v["yt"] in public
    return {k: v for k, v in src.items() if v.get("live")}


def candidates(slot, srcs, ledger):
    d0 = today()
    age = lambda e: (d0 - date.fromisoformat(e["date"])).days  # noqa: E731
    recent = {e["src"] for e in ledger if age(e) < 3}
    order = sorted(srcs, key=lambda t: int(t) >> 32, reverse=True)      # TikTok id -> post time, newest first
    avail = [t for t in order if t not in recent]
    uses = {t: sum(e["src"] == t for e in ledger) for t in order}
    rnd = random.Random(d0.isoformat() + str(slot))
    ever = sorted(avail, key=lambda t: (uses[t], rnd.random()))
    if slot == 1:
        first = [t for t in order[:3] if t in avail]
        return first + [t for t in ever if t not in first]
    return ever


def timed_transcript(W):
    lines, cur = [], []
    for w in W:
        if cur and (w[0] - cur[-1][1] > 0.6 or len(cur) >= 14
                    or (len(cur) >= 6 and cur[-1][2].rstrip().endswith((".", "?", "!")))):
            lines.append(cur)
            cur = []
        cur.append(w)
    if cur:
        lines.append(cur)
    return "\n".join(f"[{ln[0][0]:.2f}-{ln[-1][1]:.2f}] " + " ".join(x[2] for x in ln) for ln in lines)


def ask_plan(src_id, info, W, ledger, feedback=""):
    used_here = [e["cuts"] for e in ledger if e["src"] == src_id]
    used_hooks = [" / ".join(e["hook"]) for e in ledger]
    used_titles = [e["title"] for e in ledger]
    text = (f"Long vlog title on the channel: {info.get('title', '')}\n\n"
            f"Ranges of THIS video already used for Shorts (stay 30 s away): {json.dumps(used_here)}\n"
            f"Hooks already used: {json.dumps(used_hooks, ensure_ascii=False)}\n"
            f"Titles already used: {json.dumps(used_titles, ensure_ascii=False)}\n\n"
            f"Timed transcript:\n{timed_transcript(W)}")
    if feedback:
        text += "\n\nYOUR PREVIOUS PLAN FAILED: " + feedback + " Fix it."
    return claude_call.structured(PLAN_SYSTEM, text, PLAN_SCHEMA, model="claude-opus-5-5", max_tokens=8000)


def check_plan(p, W, ledger, src_id):
    cuts = vshort.snap(p.get("cuts") or [], W)
    if not cuts:
        return "no cuts that contain words"
    if sum(b - a for a, b in cuts) / 1.05 > 80:
        return "too long (over 75 s)"
    if sum(b - a for a, b in cuts) < 14:
        return "too short (under 15 s)"
    for e in ledger:
        if e["src"] != src_id:
            continue
        for a, b in cuts:
            for x, y in e["cuts"]:
                if a < y + 30 and b > x - 30:
                    return f"cut [{a},{b}] is within 30 s of an already used range [{x},{y}]"
    if len(p.get("hook") or []) != 2:
        return "hook must be exactly 2 lines"
    if len(p["title"]) > 100 or "#shorts" not in p["title"].lower():
        return "title must be <= 100 characters and contain #shorts"
    p["cuts"] = cuts
    return ""


def b64img(path):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(Path(path).read_bytes()).decode()}}


def review(out, params, res, p, work):
    strip = vshort.sheet(out, work / "sheet.jpg")
    first = work / "first6.jpg"
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-t", "6", "-i", str(out), "-vf",
                    "fps=2,scale=200:-2,tile=6x2", "-frames:v", "1", "-q:v", "4", str(first)], check=True)
    content = [{"type": "text", "text": "Frames through the whole Short:"}, b64img(strip),
               {"type": "text", "text": "Its first 6 seconds (2 frames per second):"}, b64img(first),
               {"type": "text", "text": f"hook_y={params.get('hook_y', 330)} cap_y={params.get('cap_y', 1330)} "
                f"caps_from={params.get('caps_from', 0)}\nHook: {' / '.join(p['hook'])}\nTitle: {p['title']}\n"
                f"Spoken words: {res['spoken']}"}]
    return claude_call.structured(CHECK_SYSTEM, content, CHECK_SCHEMA, model="claude-opus-5-5", max_tokens=3000)


def get_video(channel, tid, yt_long, work):
    from src.tiktok_downloader import download_video, download_video_hq
    url = f"https://www.tiktok.com/@{channel['tiktok_username']}/video/{tid}"
    path, note = download_video_hq(url, tid, work)
    if path:
        return path
    log.info("1080p path gave %s - normal download", note)
    path = download_video(url, tid, work)
    if path:
        return path
    import yt_dlp   # TikTok original gone: our own public long upload has the same video
    tmpl = str(work / f"yt_{tid}.%(ext)s")
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "outtmpl": tmpl, "merge_output_format": "mp4",
                           "format": "bv*[ext=mp4][height<=1920]+ba[ext=m4a]/b[ext=mp4]/b"}) as y:
        y.extract_info(f"https://www.youtube.com/watch?v={yt_long}", download=True)
    return next(iter(sorted(work.glob(f"yt_{tid}.*"))), None)


def make_one(channel, tid, info, ledger, work):
    """-> (plan, result) or (None, reason)."""
    src = get_video(channel, tid, info["yt"], work)
    if not src:
        return None, "download failed"
    W = transcribe.words(src, tid)
    if len(W) < 80:
        return None, "almost no speech"
    feedback = ""
    for attempt in range(3):
        p = ask_plan(tid, info, W, ledger, feedback)
        if not p["usable"]:
            return None, "Claude: no Short-worthy moment - " + p["why"][:150]
        err = check_plan(p, W, ledger, tid)
        if err:
            feedback = err
            log.info("plan rejected (%s), asking again", err)
            continue
        params = {"src": str(src), "words": W, "out": str(work / f"{p['slug'][:40]}.mp4"), "hook": p["hook"],
                  "cuts": p["cuts"], "speed": 1.05, "hook_secs": 4.2, "hook_y": 330, "cap_y": 1330,
                  "caps_from": 0, "hook_size": 68, "hook2_size": 58}
        try:
            res = vshort.render(dict(params))
        except vshort.Stop as exc:
            feedback = str(exc)
            log.info("render stopped (%s), asking again", exc)
            continue
        chk = review(res["out"], params, res, p, work)
        log.info("check: ok=%s problems=%s caps_from=%s hook_y=%s cap_y=%s", chk["ok"], chk["problems"],
                 chk["caps_from"], chk["hook_y"], chk["cap_y"])
        if not chk["ok"]:
            fix = {"caps_from": max(0.0, float(chk["caps_from"])),
                   "hook_y": min(520, max(200, chk["hook_y"])), "cap_y": min(1450, max(1150, chk["cap_y"]))}
            if any(fix[k] != params[k] for k in fix):
                params.update(fix)
                try:
                    res = vshort.render(dict(params))
                except vshort.Stop as exc:
                    feedback = str(exc)
                    continue
                chk = review(res["out"], params, res, p, work)
                log.info("re-check: ok=%s problems=%s", chk["ok"], chk["problems"])
            if not chk["ok"]:
                feedback = "the finished Short failed the check: " + "; ".join(chk["problems"])
                continue
        return {**p, "cuts": res["cuts"], "params": {k: params[k] for k in ("hook_y", "cap_y", "caps_from")}}, res
    return None, "no passing Short after 3 plans: " + feedback[:150]


def upload(channel, p, res, yt_long):
    from googleapiclient.http import MediaFileUpload
    from thumbnails import youtube
    # owner 2026-12-19: no vlog link in the description (nobody clicks it)
    desc = f"{p['description'].strip()}\n\n{p['hashtags'].strip()}"
    body = {"snippet": {"title": p["title"][:100], "description": desc[:4900],
                        "tags": ["college vlog", "college life", "alabama", "day in my life", "shorts"],
                        "categoryId": str(channel.get("youtube_category_id", "22"))},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}
    req = youtube(channel).videos().insert(part="snippet,status", body=body,
                                           media_body=MediaFileUpload(res["out"], chunksize=-1, resumable=True,
                                                                      mimetype="video/mp4"))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="channel_6")
    ap.add_argument("--slot", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--src", default="")
    a = ap.parse_args()
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        log.error("no Claude subscription token - no Short without Claude (owner rule)")
        return 1
    channel = channel_cfg(a.channel)
    ledger = load(LEDGER, [])
    d0 = today().isoformat()
    if not a.dry_run and any(e["date"] == d0 and str(e["slot"]) == str(a.slot) for e in ledger):
        log.info("slot %s of %s is already done", a.slot, d0)
        return 0
    con = db(a.channel)
    srcs = sources(a.channel, con)
    passed = load(PASSED, {})
    order = [a.src] if a.src else candidates(a.slot, srcs, ledger)
    today_srcs = {e["src"] for e in ledger if e["date"] == d0}
    if not a.src:   # never the other slot's source today; a video with no Short moment rests 14 days
        order = [t for t in order if t not in today_srcs
                 and (today() - date.fromisoformat(passed.get(t, "2000-01-01"))).days >= 14]
    log.info("%d public long videos as sources; trying %s", len(srcs), order[:4])
    OUT.mkdir(exist_ok=True)
    for tid in order[:4]:
        work = Path(tempfile.mkdtemp(prefix=f"short_{tid}_"))
        try:
            p, res = make_one(channel, tid, srcs.get(tid) or load(SOURCES, {}).get(tid), ledger, work)
        except Exception as exc:  # noqa: BLE001
            if "no working Claude access" in str(exc):
                log.error("Claude subscription unavailable - nothing uploaded: %s", str(exc)[:300])
                return 1
            log.warning("source %s failed: %s", tid, str(exc)[:300])
            continue
        if p is None:
            log.info("source %s passed over: %s", tid, res)
            if res.startswith("Claude: no Short-worthy") and not a.dry_run:
                passed[tid] = d0
                PASSED.write_text(json.dumps(passed, indent=1), encoding="utf-8")
            continue
        final = OUT / f"{d0}_{a.slot}_{p['slug'][:40]}.mp4"
        Path(res["out"]).replace(final)
        res["out"] = str(final)
        (OUT / f"{d0}_{a.slot}_plan.json").write_text(json.dumps({**p, "src": tid, "res": {
            k: v for k, v in res.items() if k != "spoken"}}, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("Short ready: %s | %.1fs | hook %s | title %s", final.name, res["seconds"], p["hook"], p["title"])
        if a.dry_run:
            log.info("DRY RUN - not uploaded")
            return 0
        yt = upload(channel, p, res, srcs[tid]["yt"])
        ledger.append({"date": d0, "slot": str(a.slot), "src": tid, "yt_long": srcs[tid]["yt"], "cuts": p["cuts"],
                       "hook": p["hook"], "title": p["title"], "yt": yt, "seconds": res["seconds"],
                       "by": "cloud shorts_from_long.py"})
        LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
        os.environ.setdefault("DB_PAGE_ID", a.channel)
        from src import db as appdb
        appdb.mark_uploaded(a.channel, f"cut:{tid}:{d0}:{a.slot}", yt, format_type="short_cut",
                            tiktok_url=f"https://youtu.be/{srcs[tid]['yt']}", tiktok_title=p["title"])
        log.info("UPLOADED Short https://youtube.com/shorts/%s from long %s", yt, srcs[tid]["yt"])
        return 0
    log.error("no Short made today (all candidate sources passed over)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
