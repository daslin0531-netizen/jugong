"""Offline-only tests of the actual PC Direct state machine, serial grammar and parser.

Run with python -I -B -X utf8 test_direct.py.
No network or board is involved. All traffic stays in FakeSocket.
"""
from contextlib import ExitStack
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ram


def checksum(data):
    """Independent CRC-8/ATM implementation for protocol conformance checks."""
    value = 0
    for byte in data:
        for shift in reversed(range(8)):
            high = (value >> 7) ^ ((byte >> shift) & 1)
            value = (value << 1) & 255
            if high:
                value ^= 7
    return ("%02X" % value).encode("ascii")


def response(request, status="READY", kp=10, version=4, ticket=None):
    if ticket is None:
        ticket = "0090ABCD" if status == "READY" else "00000000"
    msg = f"P2R,{request},{ticket},{version},{kp},16,0,1,{status}".encode("ascii")
    return b"#" + msg + b"*" + checksum(msg)


def sample(seq, tick, on=1, speed=0, lag=2):
    return (f"seq:{seq},tick:{tick},p2_on:{on},p2_rx:{(tick-lag)&0xffffffff},"
            f"p2_v:{speed}").encode("ascii")


class FakeSocket:
    def __init__(self):
        self.out = []
        self.events = iter(())
        self.closed = False
        self.fail_write = False

    def sendall(self, data):
        if self.closed:
            raise AssertionError("send after shutdown")
        found = re.fullmatch(rb"!((?:P2Q,[0-9A-F]{8}|P2K,[0-9A-F]{8},[0-9A-F]{8},(?:05|09|10|15|20)))\*([0-9A-F]{2})\n",data)
        if not found or checksum(found[1]) != found[2]:
            raise AssertionError("not a permitted serial request")
        fields = found[1].decode("ascii").split(",")
        self.out.append(fields)
        if fields[0] == "P2K" and self.fail_write:
            raise BrokenPipeError()

    @property
    def writes(self):
        return [fields for fields in self.out if fields[0] == "P2K"]

    @property
    def last_id(self):
        return self.out[-1][1]

    def settimeout(self, value):
        self.timeout = value

    def recv(self, n):
        event = next(self.events, b"")
        if isinstance(event, Exception):
            raise event
        if len(event)>n:
            raise AssertionError("fake chunk exceeds recv bound")
        return event

    def shutdown(self, how):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.ms = 100000
        self.s = FakeSocket()
        self.events = []
        self.allowed = True
        self.seq, self.tick = 0, 100
        self.kp, self.version = 10, 4
        self.tab = "owner"
        self.stack.enter_context(patch.object(ram,"socket", SimpleNamespace(
            create_connection=lambda *args, **opts:self.s, timeout=TimeoutError, SHUT_RDWR=2)))
        self.stack.enter_context(patch.object(ram,"now",lambda:self.ms/1000))
        self.stack.enter_context(patch.object(ram,"time",SimpleNamespace(
            time_ns=lambda:self.ms*1_000_000)))
        self.d = ram.Direct()
        self.d.car._now = self.d.car._mono = lambda:self.ms
        self.d.bind(lambda:self.allowed, self.log)
        self.d.sock, self.d.owner = self.s, self.tab
        self.d.running = self.d.connected = True

    def log(self,*event):
        self.events.append(event)

    def logs(self):
        return [x[0] for x in self.events]

    def diagnostic(self,n=1,step=20,**opts):
        for _ in range(n):
            self.ms += step
            self.tick = (self.tick+step) & 0xffffffff
            self.seq = (self.seq+1) & 0xffffffff
            self.feed(sample(self.seq,self.tick,**opts))

    def feed(self,line):
        self.d._receive(self.s,line)

    def advance(self):
        self.d._advance(self.s)

    def answer(self,status="READY",ticket=None,kp=None,version=None,request=None):
        line = response(request or self.s.last_id,status,
                        self.kp if kp is None else kp,
                        self.version if version is None else version,ticket)
        self.feed(line)
        return line

    def start(self,mode="READY"):
        self.diagnostic(7)
        self.advance()
        self.assertFalse(self.s.out)
        self.diagnostic()
        self.advance()
        self.assertEqual(self.s.out[-1][0],"P2Q")
        self.first = self.answer(mode,kp=0 if mode=="WAIT" else self.kp)
        self.assertEqual(self.d.state(self.tab)["ready"],mode=="READY")

    def offer(self):
        self.target = 9 if self.kp==10 else 10
        msg = self.d.query("p2_offer","p2",self.target)
        self.assertTrue(msg["ok"],msg)
        self.assertEqual((msg["kp"],msg["proposal"],msg["version"]),(self.kp,self.target,self.version))
        self.assertEqual(msg["source"],"mcu_p2_ram")
        self.assertIs(msg["zero"],True)
        self.assertNotIn("id",msg)
        self.id = self.d.state(self.tab)["proposal"]["id"]
        self.assertEqual(len(self.id),32)
        self.assertFalse(self.s.writes)

    def confirm(self):
        self.diagnostic(26)
        self.assertTrue(self.d.decide(self.id,True))
        self.assertFalse(self.d.decide(self.id,True))
        self.assertEqual(self.d.query("p2_read","p2",0)["reason"],"busy")
        self.advance()
        self.assertEqual(self.s.out[-1][0],"P2Q")
        self.pre = self.s.last_id
        self.assertNotEqual(self.pre,self.s.out[0][1])
        self.assertFalse(self.s.writes)

    def before(self):
        self.start()
        self.offer()
        self.confirm()

    def write(self):
        self.before()
        self.answer(ticket="1234AABB")
        self.assertEqual(len(self.s.writes),1)
        self.assertEqual(self.s.writes[0][2:],["1234AABB",f"{self.target:02d}"])
        self.new = (self.version+1)&65535
        self.assertNotIn("P2_VERIFIED",self.logs())

    def ack(self):
        self.write()
        self.written = self.answer("OK",kp=self.target,version=self.new)
        self.assertIn("P2_ACK",self.logs())
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual([m[0] for m in self.s.out],["P2Q","P2Q","P2K","P2Q"])
        self.assertEqual(len({m[1] for m in self.s.out}),4)

    def success(self):
        self.ack()
        self.feed(self.written)
        self.feed(self.first)
        self.assertNotIn("P2_VERIFIED",self.logs())
        received = self.answer("LOCK",kp=self.target,version=self.new)
        self.feed(received)
        self.assertEqual(self.logs().count("P2_VERIFIED"),1)
        self.assertFalse(self.d.decide(self.id,True))
        value = self.d.query("p2_read","p2",0)
        self.assertEqual((value["kp"],value["version"],value["proposal"]),(self.target,self.new,None))
        self.assertEqual(self.d.query("p2_offer","p2",self.kp)["reason"],"locked")
        self.assertEqual(len(self.s.writes),1)

    def test_complete_10_to_9_and_locked_independent_read(self):
        self.success()

    def test_complete_9_to_10_with_version_and_sample_wrap(self):
        self.kp,self.version = 9,65535
        self.seq,self.tick = 0xfffffffc,0xffffffbe
        self.success()

    def test_protocol_crc_and_reply_constraints(self):
        self.assertEqual(checksum(b"123456789"),b"F4")
        self.assertEqual(ram.crc(b"123456789"),b"F4")
        code="01234567"
        for bad in (response(code,version=65536),response(code,kp=8),response(code,status="OK",kp=0),
                    response(code,status="WAIT",kp=10),response(code,status="LOCK",ticket="33333333"),
                    response(code,ticket="00000000"),response(code,status="ERROR"),
                    response(code.lower()+"a"),response(code)+b"x",response(code)[:-2]+b"xx"):
            self.assertIsNone(ram.reply(bad))
        self.assertFalse(self.s.out)

    def test_only_owner_sees_token_and_voice_has_no_commit(self):
        self.start()
        self.assertFalse(self.d.open("other"))
        self.assertTrue(self.d.open(self.tab))
        for tool,key,win in (("p2_write","p2",9),("p2_confirm","p2",9),("p2_offer","p2",8),
                             ("p2_offer","p2",9.0),("p2_offer","p2",True),("p2_read","p2",10),
                             ("p2_offer","pit",9)):
            self.assertEqual(self.d.query(tool,key,win),{"ok":False,"reason":"invalid"})
        self.assertEqual(self.d.query("p2_offer","p2",10)["reason"],"same")
        self.offer()
        self.assertNotIn(self.id,str(self.d.state("other")))
        self.assertNotIn(self.id,str(self.d.query("p2_read","p2",0)))
        self.assertEqual(self.d.query("p2_offer","p2",9)["reason"],"pending")
        self.assertFalse(self.d.decide(self.id,True))
        self.diagnostic(26)
        self.assertFalse(self.d.decide("wrong",True))
        self.assertFalse(self.d.decide(self.id,1))
        self.assertTrue(self.d.decide(self.id,False))
        self.assertFalse(self.d.decide(self.id,True))
        self.assertIn("P2_REJECT",self.logs())
        self.assertFalse(self.s.writes)

    def test_old_decision_cannot_consume_new_proposal(self):
        self.start()
        self.offer()
        prior=self.id
        self.diagnostic(26)
        self.assertTrue(self.d.decide(prior,False))
        self.offer()
        self.assertNotEqual(prior,self.id)
        self.diagnostic(26)
        self.assertFalse(self.d.decide(prior,True))
        self.assertTrue(self.d.decide(self.id,False))
        self.assertFalse(self.s.writes)

    def test_wait_is_not_zero_gain(self):
        self.start("WAIT")
        self.assertFalse(self.d.query("p2_read","p2",0)["ok"])
        self.assertIsNone(self.d.state(self.tab).get("kp"))
        self.assertFalse(self.s.writes)

    def test_locked_still_readable_but_cannot_offer(self):
        self.start("LOCK")
        self.assertEqual(self.d.query("p2_read","p2",0)["kp"],10)
        self.assertEqual(self.d.query("p2_offer","p2",9)["reason"],"locked")
        self.assertFalse(self.s.writes)

    def test_expiry_at_thirty_seconds_with_continuous_updates(self):
        self.start()
        self.offer()
        for i in range(60):
            self.diagnostic(25)
            self.advance()
            self.answer()
            if i==58:self.assertEqual(self.d.state(self.tab)["proposal"]["remaining"],1)
        self.assertFalse(self.d.decide(self.id,True))
        self.assertIn("P2_EXPIRED",self.logs())
        self.assertFalse(self.s.writes)

    def test_monitor_change_expires_pending(self):
        self.start()
        self.offer()
        self.diagnostic(26)
        self.advance()
        self.answer(version=5)
        self.assertFalse(self.d.decide(self.id,True))
        self.assertFalse(self.s.writes)

    def test_before_rejects_changed_version(self):
        self.before()
        self.answer(version=5)
        self.assertIn("P2_ABORT",self.logs())
        self.assertFalse(self.s.writes)

    def test_before_rejects_changed_gain(self):
        self.before()
        self.answer(kp=9)
        self.assertIn("P2_ABORT",self.logs())
        self.assertFalse(self.s.writes)

    def test_before_rejects_lock(self):
        self.before()
        self.answer("LOCK")
        self.assertIn("P2_ABORT",self.logs())
        self.assertFalse(self.s.writes)

    def test_preflight_replaced_by_new_session(self):
        self.before()
        self.d.bind(lambda:True,self.log)
        self.answer()
        self.assertFalse(self.s.writes)

    def test_revoked_permission_before_preflight_response(self):
        self.before()
        self.allowed=False
        self.answer()
        self.assertFalse(self.s.writes)
        self.assertEqual(self.d.query("p2_read","p2",0)["reason"],"offline")

    def test_wrong_or_reused_request_crc_and_timeout(self):
        self.before()
        self.feed(self.first)
        self.feed(response(self.pre)[:-2]+b"XX")
        self.feed(response(self.pre,ticket="00000000"))
        self.assertFalse(self.s.writes)
        self.diagnostic(56)
        self.answer()
        self.advance()
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.job)
        self.assertFalse(self.d.decide(self.id,True))

    def test_fresh_ticket_does_not_excuse_stale_telemetry(self):
        self.before()
        self.ms+=651
        self.answer()
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.job)

    def test_nonzero_feedback_aborts_before_write(self):
        self.before()
        self.diagnostic(speed=-3)
        self.answer()
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.job)

    def test_gap_aborts_before_write(self):
        self.before()
        self.seq+=1
        self.diagnostic()
        self.answer()
        self.assertFalse(self.s.writes)

    def test_invalid_signed_value_aborts_before_write(self):
        self.before()
        self.diagnostic(speed=32768)
        self.answer()
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.job)

    def test_broken_telemetry_aborts_before_write(self):
        self.before()
        self.feed(b"seq:35,tick:800,p2_on:1,p2_rx:798,p2_v:---")
        self.answer()
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.job)

    def test_expired_feedback_cancels_offer(self):
        self.start()
        self.offer()
        self.diagnostic(lag=100)
        self.diagnostic(26)
        self.assertFalse(self.d.decide(self.id,True))
        self.assertFalse(self.s.writes)

    def test_deny_no_second_write(self):
        self.write()
        self.answer("DENY")
        self.advance()
        self.assertIn("P2_DENIED",self.logs())
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual(len(self.s.writes),1)

    def test_wrong_ack_version_rejects_result(self):
        self.write()
        self.answer("OK",kp=self.target,version=self.version)
        self.assertIn("P2_VERIFY_FAILED",self.logs())
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual(len(self.s.writes),1)

    def test_ack_alone_not_sufficient(self):
        self.ack()
        self.answer("LOCK",kp=self.kp,version=self.new)
        self.assertIn("P2_VERIFY_FAILED",self.logs())
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual(len(self.s.writes),1)

    def test_lost_ack_no_retry_or_success(self):
        self.write()
        old=self.s.last_id
        self.diagnostic(56)
        self.advance()
        self.answer("OK",kp=self.target,version=self.new,request=old)
        self.diagnostic(20)
        self.advance()
        self.answer("LOCK",kp=self.target,version=self.new)
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual(len(self.s.writes),1)

    def test_close_before_ack(self):
        self.write()
        self.d.close()
        self.assertTrue(self.s.closed)
        self.answer("OK",kp=self.target,version=self.new)
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertEqual(len(self.s.writes),1)
        self.assertFalse(self.d.state(self.tab)["connected"])
        self.assertFalse(self.d.car.snapshot()["online"])

    def test_loop_fragmentation_crlf_then_disconnect_clears_snapshots(self):
        def chunks():
            block=b"".join(sample(i,100+i*20)+b"\r\r\n" for i in range(1,9))
            yield block[:8]
            yield block[8:]
            self.assertEqual(self.d.total,8)
            self.assertFalse(self.d.car.poll()["online"])
            msg=response(self.s.last_id)+b"\r\n"
            yield msg[:10]
            yield TimeoutError()
            yield msg[10:]
            self.ms+=40
            yield sample(9,280)+b"\n"+sample(10,300)+b"\n"
            self.assertTrue(self.d.car.poll()["online"])
            self.offer()
            yield b""
        self.s.events=chunks()
        self.d._loop(self.d.gen)
        self.assertFalse(self.d.running)
        self.assertFalse(self.s.writes)
        self.assertIsNone(self.d.pending)
        self.assertFalse(self.d.car.snapshot()["online"])

    def test_oversize_fragment_closes_without_query(self):
        self.s.events=iter((b"a"*1025,))
        self.d._loop(self.d.gen)
        self.assertFalse(self.d.connected)
        self.assertFalse(self.s.out)

    def test_socket_exception_after_approved_packet_is_never_retried(self):
        def chunks():
            yield b"".join(sample(i,100+i*20)+b"\n" for i in range(1,9))
            yield response(self.s.last_id)+b"\n"
            self.offer()
            self.ms+=510
            self.assertTrue(self.d.decide(self.id,True))
            yield sample(9,280)+b"\n"
            self.s.fail_write=True
            yield response(self.s.last_id,ticket="12345678")+b"\n"
        self.s.events=chunks()
        self.d._loop(self.d.gen)
        self.assertEqual(len(self.s.writes),1)
        self.assertIn("P2_VERIFY_FAILED",self.logs())
        self.assertNotIn("P2_VERIFIED",self.logs())
        self.assertFalse(self.d.connected)


if __name__=="__main__":
    unittest.main(verbosity=2)
