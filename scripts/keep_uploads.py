"""python scripts/keep_uploads.py <db this run wants to save> <db that is on main now>

No run may erase what another run has saved. 22 Dec 2026: a queued Shorts run started from an old copy,
saved that copy, and with it wiped the record of the long video that had gone up two minutes earlier, so
the retry uploaded the same vlog again. Rows that only main knows are carried over first."""
import sqlite3
import sys


def keep(ours: str, theirs: str) -> int:
    c = sqlite3.connect(ours)
    c.execute("ATTACH DATABASE ? AS m", (theirs,))
    mine = {r[0] for r in c.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    saved = 0
    with c:
        for (t,) in c.execute("SELECT name FROM m.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            if t not in mine:
                continue
            have = [r[1] for r in c.execute(f"PRAGMA main.table_info({t})")]
            cols = [r[1] for r in c.execute(f"PRAGMA m.table_info({t})") if r[1] in have]
            if t == "runs":                                   # numbered rows: compare by when they started
                cols = [x for x in cols if x != "id"]
                q = ", ".join(cols)
                saved += c.execute(f"INSERT INTO main.runs ({q}) SELECT {q} FROM m.runs a WHERE NOT EXISTS "
                                   "(SELECT 1 FROM main.runs b WHERE b.slot = a.slot AND b.started_at = a.started_at)").rowcount
                continue
            q = ", ".join(cols)
            saved += c.execute(f"INSERT OR IGNORE INTO main.{t} ({q}) SELECT {q} FROM m.{t}").rowcount
            if t == "posted_videos":                          # and an upload always beats a row that is still waiting
                saved += c.execute(f"INSERT OR REPLACE INTO main.{t} ({q}) SELECT {q} FROM m.{t} a WHERE a.status = 'uploaded' AND EXISTS "
                                   "(SELECT 1 FROM main.posted_videos b WHERE b.channel_id = a.channel_id AND b.tiktok_video_id = a.tiktok_video_id "
                                   "AND b.format_type = a.format_type AND b.status <> 'uploaded')").rowcount
    c.execute("DETACH DATABASE m")
    c.close()
    return saved


if __name__ == "__main__":
    print("rows carried over from main:", keep(sys.argv[1], sys.argv[2]))
