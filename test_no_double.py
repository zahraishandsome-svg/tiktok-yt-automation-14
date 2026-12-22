"""python test_no_double.py     the night of 22 Dec 2026 again, with its real databases: the same vlog must not go up twice"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
os.environ["DB_PAGE_ID"] = "test_no_double_tmp"
from keep_uploads import keep                                   # noqa: E402
from src import channel_runner as runner, db, youtube_channel_index as yt   # noqa: E402

REF = ROOT / "reference/double_upload_2026-12-22"
T = lambda h, m: datetime(2026, 12, 22, h, m, tzinfo=timezone.utc)
FIRST = {"id": "Pyi6VJItopc", "title": "WINTER BREAK DAY IN MY LIFE *a piece of my friend's SD card is stuck in my camera*", "seconds": 515, "published": T(17, 30)}
OTHER = {"id": "UXNPcO9g7RM", "title": "GRWM while I RANT about the VS FASHION SHOW *kylie didn't deserve the $55 million bra*", "seconds": 356, "published": T(17, 4) - timedelta(days=1)}
SECOND = "CRASHOUT DAY IN MY LIFE *a piece of my friend's SD card got stuck in my camera*"
ids = lambda p: {r[0] for r in sqlite3.connect(p).execute("SELECT youtube_video_id FROM posted_videos")}


class NoDouble(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); self.old = self.d / "old.db"; self.main = self.d / "main.db"
        shutil.copy(REF / "old_copy_of_the_shorts_run.db", self.old); shutil.copy(REF / "main_after_the_long_upload.db", self.main)

    def test_what_happened(self):
        self.assertIn("Pyi6VJItopc", ids(self.main)); self.assertNotIn("Pyi6VJItopc", ids(self.old))       # saving the old copy wiped it

    def test_old_copy_can_no_longer_erase_the_upload(self):
        self.assertGreater(keep(str(self.old), str(self.main)), 0); self.assertIn("Pyi6VJItopc", ids(self.old)); self.assertTrue(ids(self.main) <= ids(self.old))
        runs = lambda p: sqlite3.connect(p).execute("SELECT count(*) FROM runs WHERE status='success' AND run_date='2026-12-22'").fetchone()[0]
        self.assertEqual(runs(self.old), runs(self.main))

    def test_saving_twice_changes_nothing(self):
        keep(str(self.old), str(self.main)); self.assertEqual(keep(str(self.old), str(self.main)), 0)

    def test_upload_beats_waiting_row(self):
        c = sqlite3.connect(self.old); c.execute("INSERT INTO posted_videos (channel_id, tiktok_video_id, format_type, status) VALUES ('channel_6','7721925665108364575','longform','pending')"); c.commit(); c.close()
        keep(str(self.old), str(self.main)); self.assertIn("Pyi6VJItopc", ids(self.old))

    def test_own_new_rows_stay(self):
        c = sqlite3.connect(self.old); c.execute("INSERT INTO posted_videos (channel_id, tiktok_video_id, format_type, status, youtube_video_id) VALUES ('channel_6','cut:x','short_cut','uploaded','NEWSHORT001')"); c.commit(); c.close()
        keep(str(self.old), str(self.main)); self.assertTrue({"NEWSHORT001", "Pyi6VJItopc"} <= ids(self.old))

    def test_retry_sees_the_first_upload_on_youtube(self):
        self.assertEqual(yt.long_since([FIRST, OTHER], 12, T(18, 31))["id"], "Pyi6VJItopc")

    def test_next_day_is_free(self):
        self.assertIsNone(yt.long_since([FIRST, OTHER], 12, T(17, 0) + timedelta(days=1)))

    def test_new_name_same_vlog(self):
        self.assertEqual(yt.twin([OTHER, FIRST], 514.0, SECOND)["id"], "Pyi6VJItopc")

    def test_same_length_other_story_is_fine(self):
        self.assertIsNone(yt.twin([FIRST], 514.5, "GRWM FOR NIGHT 6 OUT OF 7 @ alabama *finals are next week & I'm still going out*"))

    def test_same_story_words_other_length_is_fine(self):
        self.assertIsNone(yt.twin([FIRST], 300, SECOND))

    def test_youtube_not_reachable(self):
        with mock.patch.dict(os.environ, {"YT_API_KEY": ""}): self.assertIsNone(yt.recent_longs("UCc-wdmrT3d8aoCKass2O-3A"))
        self.assertIsNone(yt.long_since(None, 12)); self.assertIsNone(yt.twin(None, 514, SECOND))

    def run_with(self, rows):
        ch = {"id": "channel_6", "upload_mode": "long_alternate", "youtube_channel_id": "UCc-wdmrT3d8aoCKass2O-3A", "min_hours_between_longs": 12, "tiktok_username": "x", "youtube_channel_name": "x"}
        con = sqlite3.connect(self.old); con.row_factory = sqlite3.Row
        with mock.patch.object(db, "start_run", return_value=1), mock.patch.object(db, "slot_already_ran", return_value=False), mock.patch.object(db, "finish_run") as fin, mock.patch.object(db, "get_connection", return_value=con), \
             mock.patch.object(yt, "recent_longs", return_value=rows), mock.patch.object(db, "upsert_channel", side_effect=RuntimeError("went on to pick a video")):
            return runner.run_channel(ch, 1), fin

    def test_whole_run_stops_even_with_the_old_database(self):
        r, fin = self.run_with([dict(FIRST, published=datetime.now(timezone.utc) - timedelta(minutes=61))]); self.assertEqual(r["status"], "skipped"); self.assertIsNone(r["youtube_url"]); self.assertEqual(fin.call_args[0][1], "skipped")

    def test_whole_run_goes_on_when_nothing_went_up_today(self):
        r, _ = self.run_with([dict(FIRST, published=datetime.now(timezone.utc) - timedelta(hours=23, minutes=30))]); self.assertIn("went on to pick a video", str(r["error"]))


if __name__ == "__main__":
    unittest.main()
