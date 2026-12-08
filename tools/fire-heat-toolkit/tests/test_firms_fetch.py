"""Tests for firms_fetch.py. Offline: the network is a fake opener. CONSTRUCTED fixtures, not real detections.
written by: Claude (claude-opus-5-5) · fire-heat rebuild · 2026-12-07 · co-authored, CC0
"""
import io
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import firms_fetch as ff  # noqa: E402

HEAD = ("latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,"
        "bright_ti5,frp,daynight\n")
NOW = datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc).timestamp()


def row(lat, lon, date, t, frp="5.0", conf="n", dn="D"):
    return f"{lat},{lon},330.1,0.4,0.4,{date},{t},N20,VIIRS,{conf},2.0NRT,290.0,{frp},{dn}\n"


CSV = (HEAD
       + row(46.50, -87.50, "2026-06-01", "1830", "12.5", "h")
       + row(46.51, -87.49, "2026-06-02", "45", "30.0", "n", "N")      # unpadded 00:45Z
       + row(46.51, -87.48, "2026-06-02", "305", "", "l", "N")         # missing frp stays None
       + row(43.0, -91.0, "2026-06-02", "800", "3.0")                  # DRIFTLESS, outside MARQUETTE
       + row(46.5, -87.5, "2026-05-28", "1200", "99.0"))               # outside any window


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(bodies):
    calls = []

    def op(req, timeout=30):
        calls.append(req.full_url)
        b = bodies[len(calls) - 1]
        if isinstance(b, Exception):
            raise b
        return FakeResp(b.encode())
    op.calls = calls
    return op


class Parse(unittest.TestCase):
    def test_error_bodies_are_not_csv(self):
        for body in ("Invalid MAP_KEY.", "<html>503</html>", "", "   \n"):
            self.assertIsNone(ff.parse(body))

    def test_header_only_is_zero_points(self):
        self.assertEqual(ff.parse(HEAD), [])

    def test_unpadded_time(self):
        self.assertEqual(ff.acq_epoch("2026-06-02", "45"),
                         datetime(2026, 6, 2, 0, 45, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(ff.acq_epoch("2026-06-02", "2460x"))

    def test_out_of_range_or_blank_position_dropped(self):
        pts = ff.parse(HEAD + row(95.0, -87.5, "2026-06-02", "45") + row(46.5, -190.0, "2026-06-02", "45")
                       + row("", -87.5, "2026-06-02", "45") + row(46.5, -87.5, "2026-02-30", "45"))
        self.assertEqual(len(pts), 1)
        self.assertIsNone(pts[0]["t"])          # 30 February: kept as a point, never on the clock

    def test_missing_frp_is_none_not_zero(self):
        pts = ff.parse(CSV)
        self.assertIsNone(pts[2]["frp"])
        self.assertEqual(pts[0]["conf"], "h")


class Readout(unittest.TestCase):
    def setUp(self):
        self.pts = ff.parse(CSV)
        self.src = [{"source": "X", "ok": True}]

    def test_window_and_bbox(self):
        r = ff.readout("MARQUETTE", ff.REGIONS["MARQUETTE"], self.pts, self.src, NOW, NOW, 24)
        self.assertEqual(r["state"], "DETECTIONS")
        self.assertEqual(r["fire_count"], 1)
        f = r["fires"][0]
        self.assertEqual(f["n_detections"], 3)          # 1830Z Jun 1 is inside 24 h of 12:00Z Jun 2
        self.assertEqual(f["frp_max_MW"], 30.0)
        self.assertEqual(f["latest_utc"], "2026-06-02T03:05Z")
        self.assertEqual(f["night_detections"], 2)
        self.assertEqual(f["spread_vec"]["from_date"], "2026-06-01")
        self.assertIn("not a finding of no fire", r["scope"])

    def test_zero_is_its_own_state(self):
        r = ff.readout("SUPERIOR", ff.REGIONS["SUPERIOR"], self.pts, self.src, NOW, NOW, 24)
        self.assertEqual(r["state"], "NO_DETECTIONS_IN_WINDOW")
        self.assertNotIn("fires", r)

    def test_partial_sources_are_named(self):
        src = [{"source": "A", "ok": True}, {"source": "B", "ok": False}]
        r = ff.readout("MARQUETTE", ff.REGIONS["MARQUETTE"], self.pts, src, NOW, NOW, 24)
        self.assertEqual(r["sources_failed"], ["B"])


class KimiWoX35(unittest.TestCase):
    """A good header over unreadable rows, and rows whose times do not parse, are NO_DATA (JinnZ2 WO-X35 Kimi)."""
    def test_junk_row_under_header_is_no_data(self):
        self.assertIsNone(ff.parse(HEAD + "Invalid MAP_KEY\n"))

    def test_all_unclocked_is_no_data_some_unclocked_counted(self):
        bad = HEAD + row(46.5, -87.5, "2026-06-02", "12:30") + row(46.51, -87.49, "06/02/2026", "900")
        r = ff.readout("M", ff.REGIONS["MARQUETTE"], ff.parse(bad), [{"source": "X", "ok": True}], NOW, NOW, 24)
        self.assertEqual((r["state"], r["reason"]), ("NO_DATA", "UNPARSEABLE_TIMES"))
        mixed = bad + row(46.5, -87.5, "2026-06-02", "45")
        r = ff.readout("M", ff.REGIONS["MARQUETTE"], ff.parse(mixed), [{"source": "X", "ok": True}], NOW, NOW, 24)
        self.assertEqual((r["state"], r["rows_unclocked"]), ("DETECTIONS", 2))


class Network(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        ff.CACHE = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_key_is_no_data(self):
        r = ff.run_fetch("MARQUETTE", ff.REGIONS["MARQUETTE"], 1, now=NOW, key="")
        self.assertEqual((r["state"], r["reason"]), ("NO_DATA", "NO_KEY"))

    def test_all_sources_fail_is_no_data_and_key_not_leaked(self):
        op = opener_for(["Invalid MAP_KEY.", urllib.error.URLError("down"), "<html/>"])
        r = ff.run_fetch("MARQUETTE", ff.REGIONS["MARQUETTE"], 1, now=NOW, opener=op, key="SECRETKEY")
        self.assertEqual((r["state"], r["reason"]), ("NO_DATA", "UPSTREAM_ERROR"))
        self.assertNotIn("SECRETKEY", repr(r))
        self.assertEqual(len(op.calls), 3)
        self.assertTrue(all("/2" in u.rsplit(",", 1)[-1] for u in op.calls))   # days=1 asks for 2

    def test_fetch_then_cache_offline(self):
        op = opener_for([CSV, "Invalid MAP_KEY.", HEAD])
        r = ff.run_fetch("MARQUETTE", ff.REGIONS["MARQUETTE"], 1, now=NOW, opener=op, key="K")
        self.assertEqual(r["state"], "DETECTIONS")
        self.assertEqual(r["sources_failed"], ["VIIRS_NOAA21_NRT"])
        c = ff.run_cache("MARQUETTE", 1, now=NOW + 3 * 3600)
        self.assertEqual(c["state"], "DETECTIONS")
        self.assertEqual(c["data_age_hours"], 3.0)

    def test_cache_missing_and_expired(self):
        self.assertEqual(ff.run_cache("DRIFTLESS", 1, now=NOW)["reason"], "NO_CACHE")
        op = opener_for([CSV, CSV, CSV])
        ff.run_fetch("DRIFTLESS", ff.REGIONS["DRIFTLESS"], 1, now=NOW, opener=op, key="K")
        self.assertEqual(ff.run_cache("DRIFTLESS", 1, now=NOW + 25 * 3600)["reason"], "CACHE_EXPIRED")


class Cli(unittest.TestCase):
    def test_csv_mode_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad = os.path.join(d, "g.csv"), os.path.join(d, "b.csv")
            with open(good, "w") as fh:
                fh.write(CSV)
            with open(bad, "w") as fh:
                fh.write("Invalid MAP_KEY.")
            out = io.StringIO()
            old, sys.stdout = sys.stdout, out
            try:
                self.assertEqual(ff.main(["csv", good, "--now", "2026-06-02T12:00Z"]), 0)
                self.assertEqual(ff.main(["csv", bad]), 3)
            finally:
                sys.stdout = old


if __name__ == "__main__":
    unittest.main()
