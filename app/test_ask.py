import unittest
from desktop_link import parse_ask
class AskTest(unittest.TestCase):
    def test_proposals(self):
        for n in (5,9,10,15,20):
            self.assertEqual(parse_ask(f'JU3 ASK 1 p2_offer p2 {n}').groups(),('1','p2_offer','p2',str(n)))
        for fields in ('p2_offer p2 0','p2_offer p2 11','p2_read p2 20','waveform_features p2_v 15','p2_offer p2 20 extra','p2_apply p2 20'):
            self.assertIsNone(parse_ask('JU3 ASK 1 '+fields))
