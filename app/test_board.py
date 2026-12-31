"""Offline tests only. No CAM, microphone, GUI, device files, network, or vendor service.

Run beside cam_app.py and display.json. If testing from the source tree, set
JU_BOARD_ART to a *local* display.json. JU_BOARD_FONT may name a Chinese font.
"""
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
from contextlib import ExitStack
import hashlib, io, json, os, sys, unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import cam_app as c
from PIL import Image

ART = Path(os.environ.get('JU_BOARD_ART', str(ROOT/'display.json')))
FONT = os.environ.get('JU_BOARD_FONT', r'C:\Windows\Fonts\msyh.ttc')


class Clock:
    def __init__(self): self.t = 0.
    def monotonic(self): return self.t
    def sleep(self, seconds): self.t += seconds
    def monotonic_ns(self): return int(self.t * 1e9)
    def time_ns(self): return 1700000000000000000+self.monotonic_ns()


class BoardTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.clock = Clock()
        self.notes = []
        self.set(time=self.clock, log=lambda *args:self.notes.append(args),
                 _reader=True, pc_at=-1e5, pc_seq=-1, current_page=None,
                 p2_display=c.P2Display(), kp_card=c.RuntimeCard(), rpc_n=0, rpc_last={}, rpc_q=c.queue.Queue(4),
                 DEFAULTS=(10,.016,0),
                 wire=io.BytesIO(), SECONDS=95)
        for event in c.rpc_end, c.accept_begin, c.begin_requested, c.live_commands:
            event.clear()
            self.addCleanup(event.clear)
        self.image = Obj(Format=Obj(FMT_RGB888=0), from_bytes=lambda w,h,m,b,copy:b)
        self.display = Obj(show=Mock(return_value=0), close=Mock())
        self.panel = Obj(welcome=lambda elapsed,remaining,touch:b'waiting')

    def set(self, **kwargs):
        self.stack.enter_context(patch.multiple(c, **kwargs))

    def wait(self, callback=None):
        touch = Obj(read=callback) if callback else None
        action, _ = c.wait_for_start(self.panel, self.display, self.image, touch)
        self.assertFalse(c.accept_begin.is_set() or c.begin_requested.is_set())
        self.assertEqual(self.notes.count(('LOBBY',90)), 1)
        return action

    def test_valid_down_up_and_back(self):
        def gesture(x):
            t = self.clock.t
            return (x,420,True) if .34 < t < .52 else (0,0,False)
        self.assertEqual(self.wait(lambda:gesture(405)), 'TOUCH')
        self.assertGreaterEqual(self.clock.t, .52)
        self.notes.clear()
        self.clock.t = 0
        self.assertEqual(self.wait(lambda:gesture(100)), 'BACK')

    def test_no_tap_while_held_outside_or_dragging(self):
        for seq in (
            [(425,420,True,.60), (0,0,False,.70)],
            [(0,0,False,0), (425,420,True,.05), (0,0,False,.07)],
            [(0,0,False,0), (425,420,True,.40), (0,0,False,2.)],
            [(0,0,False,0), (425,420,True,.40), (455,420,True,.50), (0,0,False,.60)],
            [(0,0,False,0), (215,420,True,.40), (225,420,True,.50), (0,0,False,.60)],
            [(0,0,False,0), (221,420,True,.40), (219,420,True,.50), (0,0,False,.60)],
            [(0,0,False,0), (620,420,True,.40), (0,0,False,.50)],
        ):
            touch = c.WelcomeTouch()
            for sample in seq:self.assertIsNone(touch.read(*sample))

    def test_early_or_invalid_begin_rejected_timeout(self):
        c.host_control({'begin':1})
        def read():
            for msg in ({'begin':True}, {'begin':0}, {'begin':1,'page':2}, {'begin':'1'}):
                c.host_control(msg)
            return 0,0,False
        self.assertEqual(self.wait(read), 'TIMEOUT')
        self.assertGreaterEqual(self.clock.t, 90)
        self.assertLess(self.clock.t, 90.05)
        self.assertEqual(self.display.show.call_args.args, (b'waiting',))

    def test_web_when_touch_failed_and_no_reuse(self):
        def fault(): raise OSError('no touch')
        def shown(_frame):
            if self.clock.t > .4:c.host_control({'begin':1})
        self.display.show.side_effect = shown
        self.assertEqual(self.wait(fault), 'WEB')
        self.assertIn(('WARN','touch_unavailable'),self.notes)
        c.host_control({'begin':1})
        self.assertFalse(c.begin_requested.is_set())

    def test_cancel_overrides_web_during_lobby(self):
        def cancel():
            c.host_control({'begin':1})
            c.rpc_end.set()
            return 0,0,False
        # play() checks cancellation once more even if the tap arrived concurrently.
        action=self.wait(cancel)
        self.assertEqual('CANCEL' if c.user_cancelled() else action,'CANCEL')

    def test_line_begun_before_lobby_not_authorized(self):
        def chunks():
            yield b'{"beg'
            c.accept_begin.set()
            yield b'in":1}\n{"seen":999}\n{"page":4}\n'
            self.assertFalse(c.begin_requested.is_set())
            self.assertEqual((c.current_page,c.pc_seq),(None,-1))
            yield b'{"begin":1}\n'
            self.assertTrue(c.begin_requested.is_set())
            c.accept_begin.clear()
            c.begin_requested.clear()
            c.live_commands.set()
            yield b'{"begin":1}\n{"seen":18}\n{"page":2}\n'
            self.assertFalse(c.begin_requested.is_set())
            self.assertEqual((c.current_page,c.pc_seq),(2,18))
            yield b''
        parts=chunks()
        self.set(os=Obj(read=lambda fd,size:next(parts)))
        c.rpc_input()
        self.assertTrue(c.rpc_end.is_set())

    def test_display_failure_closed(self):
        self.display.show.return_value=-1
        with self.assertRaises(RuntimeError):
            c.wait_for_start(self.panel,self.display,self.image,None)
        self.assertFalse(self.notes or c.accept_begin.is_set())

    def test_p2_live_gate_expiry_and_repeated_sample_does_not_renew(self):
        frame=[10,101,1,99,0,2000]
        self.assertTrue(c.host_control({'p2':frame}))
        c.live_commands.set()
        self.assertIsNone(c.p2_display.read())
        c.host_control({'p2':frame})
        self.assertEqual(c.p2_display.read(),(10,101,1,99,0))
        self.clock.t=.49
        c.host_control({'p2':frame[:5]+[0]})
        self.assertEqual(c.p2_display.read()[-1],0)
        self.clock.t=.5
        self.assertIsNone(c.p2_display.read())
        c.host_control({'p2':frame})
        self.assertIsNone(c.p2_display.read())
        c.host_control({'p2':[11,121,1,119,-32768,20]})
        self.assertEqual(c.p2_display.read()[-1],-32768)
        c.host_control({'p2':None})
        self.assertIsNone(c.p2_display.read())

    def test_p2_wrapping_and_invalid_packets_clear_the_display(self):
        c.live_commands.set()
        for bad in ([1,1,1,0,0], [1,1,True,0,3,0], [1,1,0,0,3,0],
                    [1,100,1,0,3,0], [1,1,1,0,32768,0], [1,1,1,0,0,-1],
                    [1,1,1,0,0,2500], [1,1,1,0,1.0,0], [1,1,1,0,True,0],
                    [0x100000000,1,1,0,0,1], [1,1,1,2,0,1], 'payload'):
            self.set(p2_display=c.P2Display())
            c.host_control({'p2':[0xffffffff,0xfffffff5,1,0xfffffff3,32767,0]})
            self.assertEqual(c.p2_display.read()[-1],32767)
            c.host_control({'p2':[0,9,1,7,0,20]})
            self.assertEqual(c.p2_display.read()[-1],0)
            c.host_control({'p2':bad})
            self.assertIsNone(c.p2_display.read(),bad)
        c.host_control({'p2':[5,110,1,109,33,0]})
        for _ in range(2):
            c.host_control({'p2':[4,90,1,89,34,0]})
            self.assertIsNone(c.p2_display.read())
        c.host_control({'p2':[6,130,1,129,3,1],'page':2})
        self.assertIsNone(c.p2_display.read())
        self.assertIsNone(c.current_page)

    def test_fragment_crossing_activation_is_not_a_live_sample(self):
        def chunks():
            yield b'{"p2":[7,'
            c.live_commands.set()
            yield b'135,1,134,88,0]}\n'
            self.assertIsNone(c.p2_display.read())
            yield b'{"p2":[8,155,1,154,0,12]}\n'
            self.assertEqual(c.p2_display.read()[-1],0)
            yield b''
        parts=chunks()
        self.set(os=Obj(read=lambda fd,size:next(parts)))
        c.rpc_input()
        self.assertIsNone(c.p2_display.read())

    def test_pc_to_board_offline(self):
        from telemetry import Telemetry
        c.live_commands.set()
        now=lambda:self.clock.monotonic_ns()//1_000_000+100000
        rows=[[0.,0,105,1,104,202]]
        def fetch():
            return dict(meta=dict(is_conn=True,rx_hz=50,updated_at=now(),total_t_max=rows[-1][0],
                                  ch_names=['seq','tick','p2_on','p2_rx','p2_v']),
                        samples=rows,window_pts=len(rows))
        pc=Telemetry(fetch=fetch,clock=now,monotonic=now)
        self.assertFalse(pc.poll()['online'])
        self.clock.t=1.02
        rows.extend([[i*.02,i,105+i*20,1,104+i*20,i-51] for i in range(1,52)])
        s=pc.poll()
        c.host_control({'p2':[s[k] for k in ('seq','tick','p2_on','p2_rx','value','age_ms')]})
        self.assertEqual(c.p2_display.read()[-1],0)
        def query(timeout):
            _,number,tool,key,win=self.notes[-1]
            return dict(n=number,result=pc.query(tool,key,win))
        self.set(rpc_q=Obj(get=query))
        result,_=c.readonly_result('/arm_state',{'channel':'p2_v'})
        self.assertEqual(result['raw'],0)
        result,_=c.readonly_result('/waveform_features',{'channel':'p2_v','window_s':1})
        self.assertEqual((result['min'],result['max'],result['peak_to_peak']),(-50,0,50))
        self.clock.t=5.
        self.assertIsNone(c.p2_display.read())
        self.assertFalse(c.readonly_result('/arm_state',{'channel':'p2_v'})[0]['ok'])

    def test_p2_paint_no_unnecessary_redraw(self):
        c.live_commands.set()
        with c.Art(ART) as pack:
            panel=c.LivePanel(pack,c.DEFAULTS,95,FONT)
            def paint():return panel.paint(.2,True,True,2,3,True)
            for page in (1,3,4):
                panel.select(page)
                self.set(p2_display=c.P2Display())
                no_data=paint()
                c.host_control({'p2':[1,23,1,22,0,2480]})
                shown=paint()
                self.assertEqual(len(shown),640*480*3)
                self.assertNotEqual(shown,no_data)
                c.host_control({'p2':[1,23,1,22,0,2485]})
                self.assertIsNone(paint())
                self.clock.t+=.025
                self.assertEqual(paint(),no_data)

    @staticmethod
    def reply(wave=False,**overrides):
        v=dict(ok=True,tool='waveform_features' if wave else 'arm_state',channel='p2_v',
               seq=800,tick=900,p2_rx=881,p2_on=1,age_ms=18,source='live_tcp_verified')
        if wave:v.update(window_s=5,actual_s=4.998,count=251,min=-10,max=1,peak_to_peak=11)
        else:v['raw']=0
        v.update(overrides)
        return v

    def test_rpc_budget_and_fresh_answer(self):
        def answer(timeout):
            self.clock.sleep(.03)
            return {'n':c.rpc_n,'result':self.reply(age_ms=2470 if c.rpc_n==2 else 2469)}
        self.set(rpc_q=Obj(get=answer))
        self.assertFalse(c.ask_pc('arm_state','p2_v',0)['ok'])
        c.live_commands.set()
        self.assertFalse(c.ask_pc('arm_state','pit',0)['ok'])
        self.assertFalse(self.notes)
        a,note=c.readonly_result('/arm_state',{'channel':'p2_v'})
        self.assertEqual((a['raw'],a['age_ms']),(0,2499))
        self.assertIn('原始值为 0',note)
        c.host_control({'p2':[800,900,1,881,0,18]})
        a,note=c.readonly_result('/arm_state',{'channel':'p2_v'})
        self.assertFalse(a['ok'])
        self.assertNotIn('raw',a)
        self.assertIsNone(c.p2_display.read())
        self.assertIn(('OFFLINE_REJECT','p2_v'),self.notes)

    def test_reject_wrong_channel_stale_and_invalid_tool_payloads(self):
        mock=Mock()
        self.set(ask_pc=mock)
        for channel in ('pit','st','p2vt','p2_pos','3508','pitch2_speed'):
            a,_=c.readonly_result('/arm_state',{'channel':channel})
            self.assertFalse(a['ok'])
        for path,body in [('/set',{}),('/pitch2_source',{'kp':0}),('/arm_state',{'channel':'p2_v','cmd':3}),
                          ('/waveform_features',{'channel':'p2_v'}),('/waveform_features',{'channel':'p2_v','window_s':0}),
                          ('/waveform_features',{'channel':'p2_v','window_s':True}),
                          ('/waveform_features',{'channel':'p2_v','window_s':9})]:
            with self.assertRaises(ValueError):c.readonly_result(path,body)
        mock.assert_not_called()
        for bad in [dict(source='cache'),dict(age_ms=2500),dict(age_ms=-1),dict(age_ms=1.3),
                    dict(p2_rx=800),dict(p2_on=False),dict(seq=-1),dict(channel='pit'),
                    dict(raw=True),dict(raw=-32769),dict(raw=32768),dict(ok=1)]:
            mock.return_value=self.reply(**bad)
            a,note=c.readonly_result('/arm_state',{'channel':'p2_v'})
            self.assertFalse(a['ok'],bad)
            self.assertNotIn('raw',a)
        mock.return_value=self.reply(raw=-32768)
        self.assertIn('-32768',c.readonly_result('/arm_state',{'channel':'p2_v'})[1])

    def test_wave_and_source_checks(self):
        mock=Mock(return_value=self.reply(True))
        self.set(ask_pc=mock)
        def wave():return c.readonly_result('/waveform_features',{'channel':'p2_v','window_s':5})
        r,note=wave()
        self.assertEqual(r['peak_to_peak'],11)
        self.assertIn('-10 至 1',note)
        for bad in [dict(window_s=3),dict(actual_s=3.9),dict(peak_to_peak=1),dict(min=True),dict(count=3)]:
            mock.return_value=self.reply(True,**bad)
            self.assertFalse(wave()[0]['ok'])
        mock.return_value=self.reply(True,min=0,max=0,peak_to_peak=0)
        self.assertEqual(wave()[0]['peak_to_peak'],0)
        mock.return_value={'ok':False,'reason':'incomplete'}
        self.assertIn('连续 5 秒',wave()[1])
        gains=dict(ok=True,tool='pitch2_source',channel='p2',source='code_defaults_only',kp=10,ki=.016,kd=0)
        mock.return_value=gains
        a,note=c.readonly_result('/pitch2_source',{})
        self.assertEqual(a['kd'],0)
        self.assertIn('备用',note)
        self.assertIn('运行值未知',a['source'])
        for edit in [dict(kp=20),dict(kd=False),dict(kp=float('nan')),dict(source='live_tcp_verified')]:
            mock.return_value=dict(gains,**edit)
            self.assertFalse(c.readonly_result('/pitch2_source',{})[0]['ok'])

    @staticmethod
    def runtime(offer=False,**changes):
        r=dict(ok=True,tool='p2_offer' if offer else 'p2_read',channel='p2',source='mcu_p2_ram',
               kp=10,ki_milli=16,kd=0,zero=True,age_ms=15,version=65535,proposal=9 if offer else None)
        r.update(changes)
        return r

    def test_no_model_write_or_confirm_and_strict_kp_enum(self):
        self.set(ask_pc=Mock())
        for key in ('confirm','apply','write','p2_confirm','p2_apply','p2_set','p2_write','p2_cancel'):
            with self.assertRaises(ValueError):c.readonly_result('/'+key,{'kp':9})
            self.assertFalse(c.request_ok(key,'p2',9))
        for body in ({'kp':8},{'kp':11},{'kp':9.0},{'kp':True},{'kp':'10'},{'kp':9,'ki':16},
                     {'kp':10,'confirm':True},{'kp':9,'version':2},{'kp':9,'kd':0},{},None):
            with self.assertRaises(ValueError):c.readonly_result('/p2_offer',body)
        with self.assertRaises(ValueError):c.readonly_result('/p2_read',{'kp':9})
        with self.assertRaises(ValueError):json.loads('{"kp":9,"kp":10}',object_pairs_hook=c.unique_fields)
        c.ask_pc.assert_not_called()
        for args in [('p2_read','p2_v',0),('p2_offer','p2',True),('p2_read','p2',1),
                     ('p2_offer','p2_v',9),('p2_offer','p2',9.0),('p2_offer','p2',0)]:
            self.assertFalse(c.request_ok(*args))

    def test_read_runtime_separate_from_source_and_offer(self):
        c.live_commands.set()
        # PC may have a separate pending proposal. Never report it as the runtime gain.
        c.rpc_q.put({'n':1,'result':self.runtime(kp=9,version=0,proposal=10)})
        res,note=c.readonly_result('/p2_read',{})
        self.assertEqual(self.notes,[('ASK',1,'p2_read','p2',0)])
        self.assertEqual((res['kp'],res['ki_milli'],res['kd'],res['version'],res['zero']),(9,16,0,0,True))
        self.assertNotIn('proposal',res)
        self.assertIn('运行 Kp 为 9',note)
        self.assertNotIn('10',note)
        self.assertEqual(c.kp_card.view(),((9,0),None))
        self.clock.t=2.485
        self.assertEqual(c.kp_card.view(),(None,None))

    def test_offer_only_receipt_never_reports_write(self):
        c.live_commands.set()
        for i,(kp,target) in enumerate(((10,9),(9,10)),start=1):
            c.rpc_q.put({'n':i,'result':self.runtime(True,kp=kp,proposal=target)})
            res,note=c.readonly_result('/p2_offer',{'kp':target})
            self.assertEqual(self.notes[-1],('ASK',i,'p2_offer','p2',target))
            self.assertEqual((res['kp'],res['proposal'],res['status']),(kp,target,'awaiting_web_confirmation'))
            self.assertEqual(note,res['speak'])
            self.assertIn('网页确认',note)
            self.assertEqual(c.kp_card.view(),((kp,65535),target))
            self.assertEqual(c.kp_card.caption('已经写入并生效。'),note)
            self.assertNotIn('已写入',c.kp_card.caption('Kp 已写入。'))
        self.clock.t=2.5
        self.assertEqual(c.kp_card.view(),(None,10))
        self.clock.t=30
        self.assertEqual(c.kp_card.view(),(None,None))
        self.assertEqual(c.kp_card.caption('画面里有一本书。'),'画面里有一本书。')

    def test_runtime_requires_source_version_zero_output_and_freshness(self):
        for bad in (dict(tool='p2_offer'),dict(channel='p2_v'),dict(source='code_defaults_only'),
                    dict(zero=1),dict(zero=False),dict(kp=8),dict(kp=9.0),dict(kp=True),
                    dict(ki_milli=16.0),dict(ki_milli=17),dict(kd=False),dict(kd=3),
                    dict(age_ms=-1),dict(age_ms=2500),dict(age_ms=True),dict(age_ms=0.1),
                    dict(version=-1),dict(version=True),dict(version=65536),dict(proposal=1)):
            self.assertFalse(c.checked_reply(self.runtime(**bad),'p2_read','p2',0)['ok'],bad)
        for proposal in (None,10,True,9.0,11):
            self.assertFalse(c.checked_reply(self.runtime(True,proposal=proposal),'p2_offer','p2',9)['ok'])
        self.assertFalse(c.checked_reply(self.runtime(True,kp=9),'p2_offer','p2',9)['ok'])
        d=self.runtime()
        del d['proposal']
        self.assertFalse(c.checked_reply(d,'p2_read','p2',0)['ok'])
        self.assertTrue(c.checked_reply(self.runtime(age_ms=2400),'p2_read','p2',0,99)['ok'])
        self.assertFalse(c.checked_reply(self.runtime(age_ms=2400),'p2_read','p2',0,100)['ok'])

    def test_runtime_failure_never_falls_back_to_source_or_speed(self):
        c.live_commands.set()
        c.host_control({'p2':[550,552,1,548,-55,0]})
        for why in ('offline','locked','stale','same','pending','busy','invalid','unknown'):
            self.set(ask_pc=Mock(return_value=dict(ok=False,reason=why,kp=10,proposal=9)))
            res,note=c.readonly_result('/p2_offer',{'kp':9})
            self.assertFalse(res['ok'])
            self.assertNotIn('kp',res)
            self.assertNotIn('proposal',res)
            self.assertEqual(c.kp_card.view(),(None,None))
            self.assertEqual(c.kp_card.caption('已生效'),note)
            self.assertEqual(c.p2_display.read()[-1],-55)
        c.rpc_end.set()
        self.assertEqual(c.kp_card.view(),(None,None))

    def test_runtime_card_repaint_and_refresh_after_web_decision(self):
        c.live_commands.set()
        with c.Art(ART) as pack:
            panel=c.LivePanel(pack,c.DEFAULTS,95,FONT)
            panel.select(1)
            def paint():return panel.paint(.2,True,True,2,3,True)
            absent=paint()
            c.rpc_q.put({'n':1,'result':self.runtime(True)})
            c.readonly_result('/p2_offer',{'kp':9})
            offer=paint()
            self.assertNotEqual(absent,offer)
            self.assertIsNone(paint())
            c.rpc_q.put({'n':2,'result':self.runtime(kp=9,version=0)})
            c.readonly_result('/p2_read',{})
            self.assertEqual(c.kp_card.view(),((9,0),None))
            self.assertNotEqual(paint(),offer)
            self.clock.t=3.
            self.assertEqual(paint(),absent)

    def test_board_handler_in_memory_offer_and_guarded_reply(self):
        # Substitute the server constructor. No socket, listener or thread is opened.
        from email.message import Message
        with patch.object(c.http.server,'HTTPServer') as http:
            http.return_value.server_port=33123
            service=c.LocalReplies()
            handler=http.call_args.args[1]
        def post(path,body):
            request=object.__new__(handler)
            request.headers=Message()
            request.headers['Host']=service.host
            request.headers['Content-Type']='application/json'
            request.headers['Content-Length']=str(len(body))
            request.path=path
            request.rfile=io.BytesIO(body)
            request.wfile=io.BytesIO()
            request.send_response=Mock()
            request.send_header=Mock()
            request.end_headers=Mock()
            request.do_POST()
            return request.send_response.call_args.args[0],json.loads(request.wfile.getvalue())
        c.live_commands.set()
        for path,body in [('/p2_offer',b'{"kp":9,"kp":10}'),('/p2_offer',b'{"kp":9,"confirm":true}'),
                          ('/p2_confirm',b'{}'),('/p2_apply',b'{}'),('/p2_read',b'{"kp":10}')]:
            self.assertEqual(post(path,body)[0],400)
        self.assertFalse(self.notes)
        c.rpc_q.put({'n':1,'result':self.runtime(True)})
        status,res=post('/p2_offer',b'{"kp":9}')
        self.assertEqual((status,res['kp'],res['proposal']),(200,10,9))
        self.assertEqual(service.take(),('data',res['speak']))
        status,reply=post('/reply',json.dumps({'text':'我已经把 Kp 写成 9 了。'}).encode())
        self.assertEqual((status,reply['speak']),(200,res['speak']))
        self.assertEqual(service.take(),('tool',res['speak']))
        self.assertEqual([x for x in self.notes if x[0]=='ASK'],[('ASK',1,'p2_offer','p2',9)])

    def test_only_local_tools_and_privacy_options(self):
        template=dict(foreground=dict(endpoint='wss://api.modelbest.cn/v1/realtime?model=minicpm-o5-realtime'),
                      video=dict(debugDump=True),background={},foregroundMemory={},audio={'echoCancel':True},
                      tools={},log={})
        app=Mock()
        path=Obj(read_text=lambda:json.dumps(template))
        class Template:
            def __truediv__(self,key):
                app(key)
                return path
        self.set(APP=Template())
        cfg=c.profile(Obj(host='127.0.0.1:33200',tool=lambda:{'name':'show_reply'}))
        app.assert_called_once_with('config.example.json')
        tools=cfg['tools']['custom']['http']
        self.assertEqual([x['name'] for x in tools],
                         ['get_pitch2_source','get_arm_state','get_waveform_features',
                          'get_pitch2_v5_results','get_pitch2_runtime','propose_pitch2_kp',
                          'inspect_tuning_trials','screen_tuning_trials','audit_tuning_candidate','show_reply'])
        for tool in tools[:-1]:self.assertTrue(tool['url'].startswith('http://127.0.0.1:33200/'))
        self.assertEqual(tools[3]['parameters']['properties'],{})
        self.assertEqual(tools[4]['parameters']['properties'],{})
        self.assertEqual(tools[5]['parameters']['required'],['kp'])
        self.assertEqual(tools[5]['parameters']['properties']['kp']['enum'],[5,9,10,15,20])
        self.assertFalse(any(t['parameters']['additionalProperties'] for t in tools[4:6]))
        self.assertEqual({x['url'].rsplit('/',1)[-1] for x in tools[4:6]},{'p2_read','p2_offer'})
        self.assertIn('语音没有确认和写入能力',cfg['foreground']['taskPrompt'])
        for tool in tools[1:3]:self.assertEqual(tool['parameters']['properties']['channel']['enum'],['p2_v'])
        self.assertFalse(cfg['video']['debugDump'] or cfg['audio']['micDebugDump']
                         or cfg['audio']['echoDebugDump'] or cfg['audio']['echoTrace']
                         or cfg['foregroundMemory']['enabled'] or cfg['background']['enabled']
                         or cfg['foreground']['tlsInsecureSkipVerify'])

    def test_busy_marker_never_removed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'busy'
            proc=Mock(returncode=1)
            self.set(BUSY=path,sp=Obj(run=lambda *a,**kw:proc,DEVNULL=0),
                     os=Obj(uname=lambda:Obj(nodename=c.HOST),path=os.path),
                     launcher=lambda:'launcher')
            self.assertEqual(c.idle(),'launcher')
            for value,kind in [(b'','empty busy marker'),(b'123','CAM busy')]:
                path.write_bytes(value)
                with self.assertRaisesRegex(RuntimeError,kind):c.idle()
                self.assertEqual(path.read_bytes(),value)
            proc.returncode=0
            with self.assertRaisesRegex(RuntimeError,'Harness active'):c.idle()

    def test_play_does_not_stage_or_launch_on_exit(self):
        class Busy:
            owner=False
            def exists(self):return self.owner
            def open(self,mode):
                self.owner=True
                return io.StringIO()
            def stat(self):return Obj(st_ino=101)
            def unlink(self):self.owner=False
        class Flag(io.StringIO):
            def fileno(self):return 101
        busy=Busy()
        def new(mode):
            self.assertEqual(mode,'x')
            busy.owner=True
            return Flag()
        busy.open=new
        maix=Obj(display=Obj(Display=lambda **kw:self.display),image=self.image,
                 touchscreen=Obj(TouchScreen=lambda:None))
        fake_sp=Obj(call=lambda *a,**kw:1,DEVNULL=0,Popen=Mock())
        self.set(BUSY=busy,os=Obj(fstat=lambda n:Obj(st_ino=n),getpid=lambda:123),
                 threading=Obj(Thread=Mock()),LivePanel=lambda *a:self.panel,
                 LocalReplies=Mock(),staged_app=Mock(),sp=fake_sp)
        with patch.dict(sys.modules,maix=maix):
            for reason in ('BACK','TIMEOUT','CANCEL'):
                with patch.object(c,'wait_for_start',return_value=(reason,None)):
                    c.play(None)
                self.assertIn(('LOBBY_EXIT',reason),self.notes)
                self.assertFalse(busy.exists())
        fake_sp.Popen.assert_not_called()
        c.LocalReplies.assert_not_called()
        c.staged_app.assert_not_called()
        self.assertEqual(self.display.close.call_count,3)
        self.assertEqual(c.wire.getvalue(),c.PACKET.pack(b'DONE',0,0,0,0)*3)

    def test_release_requires_explicit_closed_and_pid_absent(self):
        status={'pcm0c':'closed\n','pcm1p':'state: XRUN\n'}
        self.set(Path=lambda path:Obj(read_text=lambda:status[path.split('/')[-3]]),
                 sp=Obj(run=lambda *a,**kw:Obj(returncode=1),DEVNULL=0))
        c.release_check()
        self.assertEqual(self.notes[-1],('RELEASED','mic',True,'spk',False,'harness',True))
        status['pcm1p']='closed'
        c.release_check()
        self.assertEqual(self.notes[-1],('RELEASED','mic',True,'spk',True,'harness',True))
        c.sp.run=lambda *a,**kw:Obj(returncode=0)
        c.release_check()
        self.assertEqual(self.notes[-1][-1],False)
        c.Path=Mock(side_effect=OSError('absent'))
        self.assertFalse(c.pcm_closed('pcm0c'))

    def test_waveform_lobby_and_five_pages(self):
        self.assertEqual(hashlib.sha256(ART.read_bytes()).hexdigest(),c.DIGEST)
        with c.Art(ART) as pack:
            c.verify(pack)
            panel=c.LivePanel(pack,(10,.016,0),95,FONT)
            normal=panel.welcome(0,90,True)
            fallback=panel.welcome(1,89,False)
            self.assertEqual(len(normal),640*480*3)
            self.assertNotEqual(fallback,normal)
            self.assertEqual(Image.frombytes('RGB',(640,480),normal).getpixel((242,441)),(189,213,166))
            panel.notify('离线测试','tool',0)
            for n in range(5):
                panel.touch(n*128+64,455,True,n+.03)
                panel.touch(0,0,False,n+.08)
                self.assertEqual(panel.page,n)
                frame=panel.paint(n+.13,False,None,-1,0,False)
                self.assertEqual(len(frame),640*480*3)
                self.assertEqual(panel.tip,'离线测试')
            panel.touch(180,100,True,6)
            panel.touch(280,100,True,6.2)
            self.assertTrue(panel.touch(0,0,False,6.3))
            self.assertEqual(panel.page,3)

    def test_ready_needs_sound_model_frame_and_web_ack(self):
        with c.Art(ART) as pack:
            for fail in ('model','sound','frame','web',None):
                self.clock.t=0.
                self.notes.clear()
                self.set(pc_at=-1e5 if fail=='web' else 0.,
                         SECONDS=.7,pcm=lambda name:fail!='sound' or name=='pcm0c',
                         available=lambda:220000,os=Obj(pread=lambda fd,n,pos:
                         b'session.created\n' if fail!='model' and not pos else b''))
                panel=c.LivePanel(pack,(10,.016,0),95,FONT)
                vis=Obj(n=1,sent=1,state=lambda *a:None,last=None if fail=='frame' else (1,0,b''))
                def run():
                    c.interact(panel,self.display,self.image,Obj(poll=lambda:None),
                               Obj(fileno=lambda:1),Obj(take=lambda:None),None,vis)
                if fail:
                    with self.assertRaisesRegex(RuntimeError,'not ready'):run()
                else:run()
                self.assertEqual(any(n[0]=='CONVERSATION_READY' for n in self.notes),fail is None)


if __name__=='__main__':unittest.main(verbosity=2)
