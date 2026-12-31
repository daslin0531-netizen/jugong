"""Release-only checks without sockets, camera or serial hardware."""
import unittest, hashlib
from unittest.mock import patch
from pathlib import Path
import cam_app as c
import desktop_link as link
import studio
ROOT=Path(__file__).resolve().parent

class ReleaseChecks(unittest.TestCase):
    def test_integrity(self):
        self.assertEqual(link.PACK.stat().st_size,c.SIZE)
        self.assertEqual(hashlib.sha256(link.PACK.read_bytes()).hexdigest(),c.DIGEST)
        with patch.object(link.pc_tools,'current_query',return_value={'ok':False}):
            self.assertEqual(link.verified_assets(),{'ok':False})

    def test_display(self):
        pages=studio.website()
        self.assertIn('/twin/demo.html',pages)
        self.assertTrue(pages['/idle/0.png'][1].startswith(b'\x89PNG'))
        self.assertFalse(any(k.endswith('.glb') for k in pages))

    def test_waveform_state(self):
        with c.Art(link.PACK) as pack:
            voice=c.Voice(pack.spec)
            s=c.Session(lambda msg:voice.accept(msg,now=8000),'test')
            for event,turn,target in [('ready',None,'idle'),('listen','one','listening'),
                    ('think','one','thinking'),('speak','one','speaking'),('listen','two','listening'),
                    ('finish','two','idle'),('lost',None,'offline')]:
                self.assertIsNone(s.send(event,turn,at=8000))
                self.assertEqual(voice.state,target)
            for i in range(len(c.STATES)):
                self.assertEqual(len(pack.load('cat%d_0'%i)),335*341*3)

    def test_history(self):
        result,_=c.readonly_result('/v5_motion',{})
        self.assertTrue(result['ok'])
        self.assertFalse(result['camera_metrics_available'])
        self.assertEqual((result['Kp10']['position_rmse'],result['Kp20']['position_rmse']),(1197.8,619.0))
