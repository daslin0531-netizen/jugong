"""No hardware, sockets, or camera. The server's page access and freshness rules."""
from pathlib import Path
import sys, tempfile, unittest, time
from unittest.mock import patch
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import studio as w

class Check(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p=w.Studio(Path(temp.name))
        self.q=dict(tab='a'*32,sid='',visible=True,act='open',seconds=95,mirror=False)
        with patch.object(w.threading.Thread,'start'):
            c,m=self.p.handle(self.q)
        self.assertEqual(c,200);self.v=self.p.visit;self.a=self.v.s
        self.q.update(sid=m['sid'],act='pulse')
    def send(self,**kw):return self.p.handle({**self.q,**kw})
    def frames(self,lag=0,ok=True):
        t=w.now()
        self.a.begin='TOUCH';self.a.ready=True
        self.a.raw_frame=(5,t-lag,b'jpeg',0.)
        self.a.meta=(t,[4.,1,'idle',ok,'tool','TEST_ONLY',0])
    def test_second_tab(self):
        self.frames()
        other='b'*32
        self.assertEqual(self.send(tab=other)[1],{'phase':'occupied'})
        self.assertEqual(self.send(act='stop',tab=other)[0],403)
        self.assertEqual(self.send(act='open',tab=other)[0],409)
    def test_bad_start(self):
        self.assertEqual(self.send(act='begin')[0],409)
        self.a.lobby=w.now()
        self.assertEqual(self.send(act='begin',visible=False)[0],409)
        with patch.object(self.a,'send',return_value=True) as s:
            self.assertEqual(self.send(act='begin')[0],200)
            s.assert_called_once_with(b'{"begin":1}\n')
            self.assertEqual(self.send(act='begin')[0],409)
    def test_acks(self):
        self.frames()
        self.assertFalse(self.send(ack=5)[1]['talk'])
        self.assertFalse(self.send(ack=6)[1]['talk'])
        self.assertTrue(self.send(ack=5)[1]['talk'])
        self.send(ack=5);self.assertEqual(self.a.shown,1)
        self.frames(ok=False);self.assertFalse(self.send(ack=5)[1]['talk'])
        self.frames(lag=2);self.assertFalse(self.send(ack=5)[1]['talk'])
    def test_hidden(self):
        self.frames()
        x=self.send(visible=False)[1]
        self.assertFalse(x['talk']);self.assertNotIn('jpeg',x)
        self.assertFalse(x['reply'])
        self.v.monitor(w.now()+2.6);self.assertTrue(self.a.stop.is_set())
    def test_no_draw(self):
        self.frames()
        self.send()
        self.v.visible=w.now()+3.6;self.v.monitor(self.v.visible)
        self.assertTrue(self.a.stop.is_set())
    def test_stale_web(self):
        self.frames()
        self.send();self.v.sent[5]-=2
        self.assertFalse(self.send(ack=5)[1]['talk'])
    def test_page(self):
        self.frames()
        with patch.object(self.a,'control') as post:
            for i in (True,'4',5,-1):
                self.assertEqual(self.send(act='page',page=i)[0],400)
            self.send(act='page',page=4)
            post.assert_called_once_with('page',4)
    def test_end(self):
        self.frames()
        self.send();self.send(act='stop')
        x=self.send()[1];self.assertEqual(x['phase'],'closing')
        self.assertNotIn('jpeg',x);self.assertNotIn('reply',x)
        self.assertNotIn('TEST_ONLY',(self.v.log.folder/'counts.log').read_text())
    def test_no_car(self):
        with patch.object(self.p.car,'_fetch',return_value={'meta':{'is_conn':False}}) as fetch:
            for tool,win in [('arm_state',0),('waveform_features',5)]:
                for key in ['pit','p2_pos','st']:
                    self.assertEqual(w.link.pc_tools.current_query(tool,key,win),dict(ok=False,reason='unsupported'))
                self.assertEqual(w.link.pc_tools.current_query(tool,'p2_v',win),dict(ok=False,reason='disconnected'))
            self.assertEqual(fetch.call_count,2)
if __name__=='__main__':unittest.main(verbosity=2)
