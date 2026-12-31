"""Offline integration exercise of CAM proposal -> owner approval -> serial ACK -> separate board read."""
import sys,json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root))
import studio as w,cam_app as c,pc_tools as pc,ram
from test_direct import sample,FakeSocket,response

class TuneChain(unittest.TestCase):
    def test_chain(self):
        sock=FakeSocket();link=pc.LINK
        owner='3'*32
        with tempfile.TemporaryDirectory() as tmp, patch.object(w.threading.Thread,'start'):
            with patch.object(ram.socket,'create_connection',side_effect=AssertionError):
                app=w.Studio(Path(tmp))
                base=dict(visible=True,tab=owner,sid='')
                def call(act,**fields):return app.handle({**base,'act':act,**fields})
                self.assertEqual(call('link'),(200,dict(ok=True)))
                link.connected=True
                _,d=call('open',seconds=95,mirror=False)
                base['sid']=d['sid']
                a=app.visit.s;a.begin='TOUCH';a.ready=True;app.visit.allowed=True
                t=w.now();app.visit.ack_at=app.visit.visible=t
                def log(*args):
                    if args[0]=='ASK':a.query(args[1:])
                a.send=lambda msg:c.rpc_q.put(json.loads(msg))
                with patch.object(c,'log',log):
                    c.live_commands.set()
                    for i in range(8):link._receive(sock,sample(i,1000+i*21))
                    link._advance(sock)
                    link._receive(sock,response(sock.last_id,version=0))
                    self.assertEqual(c.readonly_result('/p2_read',{})[0]['kp'],10)
                    self.assertTrue(c.readonly_result('/p2_offer',{'kp':9})[0]['ok'])
                    token=link.state(owner)['proposal']['id']
                    self.assertEqual(call('apply',tab='4'*32,id=token)[0],403)
                    self.assertEqual(call('apply',id=token,kp=9)[0],400)
                    self.assertEqual(call('apply',visible=False,id=token)[0],403)
                    self.assertFalse(sock.writes)
                    link.pending['created']-=.6
                    self.assertEqual(call('apply',id=token),(200,dict(ok=True)))
                    self.assertFalse(call('apply',id=token)[1]['ok'])
                    link._advance(sock)
                    self.assertEqual(sock.writes,[])
                    link._receive(sock,response(sock.last_id,version=0))
                    self.assertEqual(len(sock.writes),1)
                    link._receive(sock,response(sock.last_id,'OK',9,1))
                    self.assertFalse(c.readonly_result('/p2_read',{})[0]['ok'])
                    link._receive(sock,response(sock.last_id,'LOCK',9,1))
                    self.assertEqual(c.readonly_result('/p2_read',{})[0]['kp'],9)
                    self.assertFalse(c.readonly_result('/p2_offer',{'kp':10})[0]['ok'])
                    self.assertEqual(len(sock.writes),1)
                    c.live_commands.clear()
                link.close()
                self.assertIn('P2_VERIFIED 10 9 1',(app.visit.log.folder/'counts.log').read_text())
if __name__=='__main__':unittest.main(verbosity=2)
