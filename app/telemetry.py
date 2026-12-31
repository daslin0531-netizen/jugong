"""仅消费本机工作台已采集的五列 Pitch2 数据，不建车端连接，不向工作台写入。

采集端约定 MCU tick 以毫秒计。网页 samples 的横轴是 MCU 相对秒，末点为 0。
4311 没有经过认证的固件身份标记。字段与时间检查可以排除旧格式、内置模拟源
和陈旧缓存，不能独立证明上报设备身份。上板前仍需人工核对固件及采集来源。
"""
from collections import deque
import http.client
import json
import math
import threading
import time


FIELDS = ["seq", "tick", "p2_on", "p2_rx", "p2_v"]
MASK = (1 << 32) - 1
MAX_AGE = 2500
PATH = "/api/live?raw=0&max_pts=2000"


def _read_live():
    # No proxy, redirects, credential files, raw logs or alternate endpoints.
    conn = http.client.HTTPConnection("127.0.0.1", 4311, timeout=0.5)
    try:
        conn.request("GET", PATH)
        response = conn.getresponse()
        if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip() != "application/json":
            raise ValueError("invalid response")
        body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise ValueError("oversize response")
        return json.loads(body)
    finally:
        conn.close()


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def _row_valid(r):
    return (type(r) is list and len(r) == 6 and _number(r[0]) and r[0] >= 0
            and all(type(x) is int for x in r[1:])
            and all(0 <= r[i] <= MASK for i in (1, 2, 4))
            and r[3] in (0, 1) and -32768 <= r[5] <= 32767)


def _feedback_error(r):
    if r[3] != 1:
        return "feedback_off"
    if ((r[2] - r[4]) & MASK) >= 100:
        return "feedback_stale"
    return None


def _step_error(prev, row):
    if ((row[1] - prev[1]) & MASK) != 1 or not 1 <= ((row[2] - prev[2]) & MASK) <= 60:
        return "gap"
    if not 1 <= ((row[4] - prev[4]) & MASK) <= 159:
        return "feedback_stale"
    return None


def _simulated(d):
    return (any(d.get(k) for k in ("sim", "simulation", "simulated", "is_sim", "is_simulated"))
            or d.get("source") in ("sim", "simulation", "mock", "replay", "demo"))


class Telemetry:
    """poll 更新快照，snapshot 零 I/O，query 重新读取工作台并沿用同一验证链。"""
    def __init__(self, *, fetch=None, clock=None, monotonic=None):
        self._fetch = fetch or _read_live
        self._now = clock or (lambda: time.time_ns() // 1_000_000)
        self._mono = monotonic or (lambda: time.monotonic_ns() // 1_000_000)
        self._state = threading.Lock()
        self._io = threading.Lock()
        self._history = deque()
        self._reset("waiting")

    def _reset(self, reason, link=False):
        self._reason = reason
        self._link = link
        self._history.clear()
        self._anchor = None
        self._updated = None
        self._count = None

    def _age(self):
        if self._updated is None:
            return None
        age = self._now() - self._updated
        if age < 0:
            return -1
        return max(age, self._age_at_read + self._mono() - self._read_at)

    def _expire(self):
        age = self._age()
        if age is not None and not 0 <= age < MAX_AGE:
            self._reset("stale")
            return None
        return age

    def _accept(self, payload):
        self._expire()
        m = payload["meta"]
        if m.get("is_conn") is not True:
            return self._reset("disconnected")
        if _simulated(payload) or _simulated(m) or m.get("ch_names") == ["rpm_tgt", "rpm_act", "pid_out"]:
            return self._reset("simulated", True)
        if m.get("ch_names") != FIELDS:
            return self._reset("schema", True)
        stamp, hz = m["updated_at"], m["rx_hz"]
        if type(stamp) is not int or stamp <= 0 or not _number(hz):
            return self._reset("invalid", True)
        age = self._now() - stamp
        if not 0 <= age < MAX_AGE:
            return self._reset("stale")
        if hz <= 0:
            return self._reset("stalled", True)
        rows = payload["samples"]
        if type(rows) is not list or not rows:
            return self._reset("waiting", True)
        n = len(rows)
        count = m.get("total_buffered_pts")
        if (n > 2000 or payload.get("window_pts") != n or payload.get("returned_pts", n) != n
                or (count is not None and (type(count) is not int or count < n))
                or not all(_row_valid(r) for r in rows)
                or any(a[0] > b[0] for a, b in zip(rows, rows[1:]))
                or not _number(m["total_t_max"]) or m["total_t_max"] != rows[-1][0]):
            return self._reset("invalid", True)

        old, prev_stamp, old_count = self._anchor, self._updated, self._count
        end = rows[-1]
        # Re-reading a single workbench batch must neither extend its lifetime nor duplicate points.
        if old is not None and stamp == prev_stamp and end == old and count == old_count:
            return
        if prev_stamp is not None and stamp <= prev_stamp:
            return self._reset("stalled", True)
        self._updated, self._age_at_read, self._read_at = stamp, age, self._mono()
        self._anchor, self._count, self._link = end.copy(), count, True

        def reject(reason):
            self._history.clear()
            self._reason = reason

        # At startup or after a break, the existing ten-second window is just a watermark.
        # It cannot prove any frame was received during this observation.
        if old is None:
            return reject(_feedback_error(end) or "waiting")
        if end[0] <= old[0] or (count is not None and old_count is not None and count < old_count):
            return reject("stalled")
        # Compare the whole watermark because many lines may share one PC timestamp.
        first = next((i + 1 for i in range(n - 1, -1, -1) if rows[i] == old), 0)
        if first == 0 and rows[0][0] <= old[0]:
            return reject("gap")
        if (count is not None and old_count is not None and count < 200000
                and count - old_count != n - first):
            return reject("gap")
        prev = old
        for r in rows[first:]:
            error = _feedback_error(r)
            if not error and (self._history or _feedback_error(prev) is None):
                error = _step_error(prev, r)
            if error:
                return reject(error)
            elapsed = self._history[-1][0] + ((r[2] - prev[2]) & MASK) if self._history else 0
            self._history.append((elapsed, r[5]))
            prev = r
        # Retain the one predecessor needed to prove coverage across an uneven window boundary.
        while len(self._history) >= 2 and self._history[-1][0] - self._history[1][0] >= 8000:
            self._history.popleft()
        self._reason = "ok" if len(self._history) >= 2 else "waiting"

    def _snapshot(self):
        age = self._expire()
        r = self._anchor
        ok = self._reason == "ok"
        tail = self._history[-1][0] if ok else 0
        samples = [[(t - tail) / 1000, v] for t, v in self._history if tail - t <= 8000] if ok else []
        return dict(online=ok, link=self._link, reason=self._reason, value=r[5] if ok else None,
                    seq=r[1] if r else None, tick=r[2] if r else None,
                    p2_on=r[3] if r else None, p2_rx=r[4] if r else None,
                    age_ms=age, samples=samples)

    def snapshot(self):
        with self._state:
            return self._snapshot()

    def poll(self):
        # Serialise requests so an older response can't replace a newer disconnect.
        # The UI does not wait on network I/O to check the snapshot's expiry.
        with self._io:
            try:
                payload = self._fetch()
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                with self._state:
                    self._reset("unavailable")
                    return self._snapshot()
            with self._state:
                try:
                    self._accept(payload)
                except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
                    self._reset("invalid")
                return self._snapshot()

    def query(self, tool, key, win):
        if tool not in ("arm_state", "waveform_features") or key != "p2_v":
            return dict(ok=False, reason="unsupported")
        wave = tool == "waveform_features"
        if type(win) is not int or (not 1 <= win <= 8 if wave else win != 0):
            return dict(ok=False, reason="window")
        self.poll()
        with self._state:
            s = self._snapshot()
            if not s["online"]:
                return dict(ok=False, reason=s["reason"])
            result = dict(ok=True, tool=tool, channel=key, source="live_tcp_verified",
                          updated_ms=self._updated, age_ms=s["age_ms"], time=self._anchor[0],
                          seq=s["seq"], tick=s["tick"], p2_rx=s["p2_rx"], p2_on=s["p2_on"])
            if not wave:
                return dict(result, raw=s["value"])
            end = self._history[-1][0]
            if end - self._history[0][0] < win * 1000:
                return dict(ok=False, reason="incomplete")
            segment = [(t, v) for t, v in self._history if end - t <= win * 1000]
            values = [v for _, v in segment]
            return dict(result, count=len(values), min=min(values), max=max(values),
                        peak_to_peak=max(values) - min(values), window_s=win,
                        actual_s=(end - segment[0][0]) / 1000)
