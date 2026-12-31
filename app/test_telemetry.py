"""独立离线测试。全部使用模拟快照，HTTP 传输测试也使用替身。"""
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from telemetry import FIELDS, MASK, Telemetry


class Feed:
    def __init__(self, tick=100, seq=0):
        self.clock = 1700000000000
        self.mono = 0
        self.data = {"meta": {"is_conn": True, "rx_hz": 50, "ch_names": FIELDS.copy()}, "samples": []}
        self.meta = self.data["meta"]
        self.rows = self.data["samples"]
        self.tick, self.seq = tick, seq
        self.error = False
        self.calls = 0
        self.add([17, 18])
        self.reader = Telemetry(fetch=self.fetch, clock=lambda: self.clock, monotonic=lambda: self.mono)

    def fetch(self):
        self.calls += 1
        if self.error:
            raise TimeoutError()
        return self.data

    def advance(self, ms):
        self.clock += ms
        self.mono += ms

    def add(self, values, dt=20):
        self.advance(len(values) * dt)
        for speed in values:
            self.tick = (self.tick + dt) & MASK
            self.seq = (self.seq + 1) & MASK
            # Deliberately give all rows of this batch the same PC timestamp.
            self.rows.append([self.mono / 1000, self.seq, self.tick, 1, (self.tick - 2) & MASK, speed])
        self.meta.update(updated_at=self.clock, total_t_max=self.mono / 1000, total_buffered_pts=len(self.rows))
        self.data.update(window_pts=len(self.rows), returned_pts=len(self.rows))


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.f = Feed()
        self.t = self.f.reader

    def denied(self, s, reason):
        self.assertFalse(s["online"])
        self.assertEqual(s["reason"], reason)
        self.assertIsNone(s["value"])
        self.assertEqual(s["samples"], [])
        json.dumps(s, allow_nan=False)

    def live(self):
        self.denied(self.t.poll(), "waiting")
        self.f.add([-123, 0])
        s = self.t.poll()
        self.assertTrue(s["online"])
        self.assertTrue(s["link"])
        self.assertEqual(s["samples"], [[-0.02, -123], [0.0, 0]])
        self.assertEqual(s["value"], 0)
        return s

    def test_no_io_on_init_or_snapshot_and_no_preexisting_samples(self):
        self.denied(self.t.snapshot(), "waiting")
        self.assertEqual(self.f.calls, 0)
        self.t.poll()
        self.f.add([-5])
        self.denied(self.t.poll(), "waiting")
        self.f.add([0])
        self.assertEqual(self.t.poll()["samples"], [[-0.02, -5], [0.0, 0]])
        self.assertEqual(self.f.calls, 3)

    def test_query_refresh_compatibility_and_signed_range(self):
        self.live()
        r = self.t.query("arm_state", "p2_v", 0)
        self.assertEqual((r["tool"], r["channel"], r["raw"], r["source"]),
                         ("arm_state", "p2_v", 0, "live_tcp_verified"))
        self.assertEqual(r["age_ms"], 0)
        self.f.add([32767, -32768])
        self.assertEqual(self.t.query("arm_state", "p2_v", 0)["raw"], -32768)
        self.assertEqual(self.f.calls, 4)

    def test_invalid_queries_do_not_fetch(self):
        for args in [("arm_state", "pit", 0), ("arm_state", "p2vt", 0), ("arm_state", "p2_v", 1),
                     ("waveform_features", "p2_v", 0), ("waveform_features", "p2_v", 9),
                     ("waveform_features", "p2_v", True), ("write", "p2_v", 0)]:
            self.assertFalse(self.t.query(*args)["ok"])
        self.assertEqual(self.f.calls, 0)

    def test_query_observes_disconnect_without_next_background_poll(self):
        self.live()
        self.f.meta["is_conn"] = False
        self.assertEqual(self.t.query("arm_state", "p2_v", 0), {"ok": False, "reason": "disconnected"})
        self.denied(self.t.snapshot(), "disconnected")
        self.f.meta["is_conn"] = True
        self.denied(self.t.poll(), "waiting")
        self.f.add([1])
        self.denied(self.t.poll(), "waiting")
        self.f.add([2])
        self.assertEqual(self.t.poll()["samples"], [[-0.02, 1], [0.0, 2]])

    def test_timeout_and_recovery(self):
        self.live()
        self.f.error = True
        self.denied(self.t.poll(), "unavailable")
        self.f.error = False
        self.denied(self.t.poll(), "waiting")

    def test_local_age_exact_boundary_and_old_batch_reread(self):
        self.live()
        self.f.advance(2499)
        self.assertEqual(self.t.poll()["age_ms"], 2499)
        self.f.advance(1)
        self.denied(self.t.snapshot(), "stale")
        self.denied(self.t.poll(), "stale")
        self.f.add([3, 4])
        self.denied(self.t.poll(), "waiting")

    def test_clock_regression_or_stalled_wall_clock(self):
        self.live()
        self.f.mono += 2500
        self.denied(self.t.snapshot(), "stale")
        self.f.meta["updated_at"] += 1
        self.denied(self.t.poll(), "stale")

    def test_status_push_cannot_refresh_cached_speed(self):
        self.live()
        self.f.advance(100)
        self.f.meta["updated_at"] = self.f.clock
        self.denied(self.t.poll(), "stalled")
        self.f.add([2, 5])
        self.assertEqual(self.t.poll()["samples"], [[-0.02, 2], [0, 5]])
        self.f.meta["rx_hz"] = 0
        self.denied(self.t.poll(), "stalled")

    def test_old_columns_wrong_order_or_simulation(self):
        for fields in [["rpm_tgt", "rpm_act", "pid_out"], FIELDS[::-1],
                       "st mp dt fc vp vy imu_p p2vt yaw gy yspd ycmd".split(),
                       ["seq", "tick", "pon", "rx_tick", "p2_v"]]:
            self.f.meta["ch_names"] = fields
            self.denied(self.t.poll(), "simulated" if len(fields) == 3 else "schema")
        self.f.meta["ch_names"] = FIELDS.copy()
        self.f.meta["sim"] = True
        self.denied(self.t.poll(), "simulated")
        del self.f.meta["sim"]
        self.f.data["source"] = "replay"
        self.denied(self.t.poll(), "simulated")

    def test_invalid_row_and_feedback_boundaries(self):
        for col, value, reason in [(1, -1, "invalid"), (1, 2, "gap"), (1, 5, "gap"),
                                   (2, 160, "gap"), (2, 221, "gap"), (3, True, "invalid"),
                                   (3, 0, "feedback_off"), (4, 158, "feedback_stale"),
                                   (4, 157, "feedback_stale"), (4, 181, "feedback_stale"),
                                   (5, 32768, "invalid"), (5, -32769, "invalid"),
                                   (5, 5.0, "invalid"), (5, False, "invalid")]:
            with self.subTest(col=col, value=value):
                f = Feed()
                f.reader.poll()
                f.add([1, 2])
                f.rows[-1][col] = value
                if col == 2:
                    f.rows[-1][4] = value - 2
                self.denied(f.reader.poll(), reason)
        f = Feed()
        f.reader.poll()
        f.add([1, 2])
        f.rows[-2][4] = f.rows[-2][2] - 100
        self.denied(f.reader.poll(), "feedback_stale")

    def test_simultaneous_uint32_wrap(self):
        f = Feed(tick=MASK - 70, seq=MASK - 3)
        f.reader.poll()
        f.add([0, -8])
        s = f.reader.poll()
        self.assertEqual((s["seq"], s["tick"], s["p2_rx"], s["value"]), (0, 9, 7, -8))
        self.assertEqual(s["samples"], [[-0.02, 0], [0, -8]])

    def test_incomplete_downsampled_and_malformed_batches(self):
        self.live()
        self.f.data["window_pts"] += 1
        self.denied(self.t.poll(), "invalid")
        self.f.data["window_pts"] -= 1
        self.f.rows[-1][0] = float("nan")
        self.denied(self.t.poll(), "invalid")
        self.f.data = {}
        self.denied(self.t.poll(), "invalid")

    def test_wave_elapsed_from_mcu_only_and_window_boundary(self):
        self.t.poll()
        self.f.add([-32768] + [0] * 48 + [32767])
        self.assertEqual(self.t.query("waveform_features", "p2_v", 1), {"ok": False, "reason": "incomplete"})
        self.f.add([0])
        r = self.t.query("waveform_features", "p2_v", 1)
        self.assertEqual((r["count"], r["max"], r["min"], r["peak_to_peak"], r["actual_s"]),
                         (51, 32767, -32768, 65535, 1))
        for _ in range(8):
            self.f.add([0] * 50)
            self.t.poll()
        self.assertEqual(len(self.t.snapshot()["samples"]), 401)
        self.assertEqual(self.t.snapshot()["samples"][0], [-8, 0])
        r = self.t.query("waveform_features", "p2_v", 8)
        self.assertTrue(r["ok"])
        self.assertEqual(r["peak_to_peak"], 0)
        self.f.seq += 1
        self.f.add([1, 2])
        self.denied(self.t.poll(), "gap")
        self.f.add([2, 3])
        self.assertEqual(self.t.query("waveform_features", "p2_v", 1)["reason"], "incomplete")

    def test_poll_io_does_not_block_snapshot(self):
        self.live()
        entered, release = threading.Event(), threading.Event()

        def slow_fetch():
            entered.set()
            release.wait(2)
            raise TimeoutError()

        self.t._fetch = slow_fetch
        thread = threading.Thread(target=self.t.poll)
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            self.f.advance(2500)
            self.denied(self.t.snapshot(), "stale")
        finally:
            release.set()
            thread.join(2)
        self.denied(self.t.snapshot(), "unavailable")

    @patch("telemetry.http.client.HTTPConnection")
    def test_transport_only_get_local_and_no_redirect(self, mock):
        conn = mock.return_value
        res = conn.getresponse.return_value
        res.status = 200
        res.getheader.return_value = "application/json; charset=utf-8"
        res.read.return_value = json.dumps(self.f.data).encode()
        t = Telemetry(clock=lambda: self.f.clock)
        self.denied(t.poll(), "waiting")
        mock.assert_called_once_with("127.0.0.1", 4311, timeout=0.5)
        conn.request.assert_called_once_with("GET", "/api/live?raw=0&max_pts=2000")
        conn.close.assert_called_once()
        res.status = 302
        self.denied(t.poll(), "unavailable")
        self.assertEqual(conn.request.call_count, 2)


if __name__ == "__main__":
    unittest.main()
