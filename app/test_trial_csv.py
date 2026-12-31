"""Offline tests. All invalid CSV variants live only in memory."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import trial_csv as tc

EXAMPLE = ROOT / 'profiles' / 'example.json'
REAL = ROOT / 'profiles' / 'pitch2.json'


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(EXAMPLE.read_text('utf8'))
        self.cfg['trials'] = self.cfg['trials'][:1]
        self.record = self.cfg['trials'][0]
        self.data = (ROOT / self.record['file']).read_text('utf8')

    def use(self, data=None, second=None):
        body = self.data if data is None else data
        def source(path, suffix, size):
            if suffix == '.json':
                return json.dumps(self.cfg).encode('utf8')
            if path.parent != EXAMPLE.parent / 'example':
                self.fail('unsafe path reached the reader')
            if second is not None and path.name == 'new.csv':
                return second.encode('utf8')
            return body.encode('utf8')
        with patch.object(tc, '_safe_file', side_effect=source):
            return tc.load_trials(EXAMPLE)

    def test_reference_measurements(self):
        self.assertEqual(tc.load_trials(REAL), dict(
            device='pitch2', condition='slow_8000', unit='counts', limit=4000,
            allowed=[5,9,10,15,20], synthetic=False, trials=[
                dict(id='kp10', kp=10, n=209, rmse=1197.8, p95=1871, peak=3628, hits=0),
                dict(id='kp20', kp=20, n=205, rmse=619.0, p95=705, peak=4000, hits=2)]))

    def test_demo(self):
        result = tc.load_trials(str(EXAMPLE))
        self.assertIs(result['synthetic'], True)
        self.assertEqual(result['allowed'], [.4, .8, 1.25])
        self.assertEqual([x['hits'] for x in result['trials']], [0,0,2])

    def test_repeated_setting(self):
        self.cfg['trials'].append(dict(self.record, id='repeat', file='profiles/example/new.csv'))
        results = self.use(second=self.data.replace(',1,55,',',1.25,55,'))
        self.assertEqual([t['kp'] for t in results['trials']], [.4,.4])

    def test_duplicate_csv_content(self):
        self.cfg['trials'].append(dict(self.record, id='copy', file='profiles/example/new.csv'))
        with self.assertRaisesRegex(ValueError, 'duplicate CSV content'):
            self.use()

    def test_duplicate_normalized_trajectory(self):
        self.cfg['trials'].append(dict(self.record, id='copy', file='profiles/example/new.csv'))
        lines = self.data.splitlines()
        shifted = [lines[0]]
        for line in lines[1:]:
            t, rest = line.split(',',1)
            shifted.append(f'{float(t)+50:.1f},' + rest.replace(',0.4,',',0.40,'))
        with self.assertRaisesRegex(ValueError, 'duplicate active trajectory'):
            self.use(second='\r\n'.join(shifted))

    def test_full_precision(self):
        precise = tc.load_trials(REAL, full_precision=True)
        rounded = tc.load_trials(REAL)
        for raw, display in zip(precise['trials'],rounded['trials']):
            self.assertNotEqual(raw['rmse'],display['rmse'])
            self.assertEqual(dict(raw,rmse=round(raw['rmse'],1)),display)
        with self.assertRaises(ValueError):
            tc.load_trials(REAL, full_precision='no')

    def test_negative_kp(self):
        self.cfg['allowed'] = [.4,-.5]
        with self.assertRaises(ValueError):
            self.use()
        self.cfg['allowed'] = [.4]
        self.record['kp'] = -.4
        with self.assertRaises(ValueError):
            self.use()

    def test_bad_data(self):
        for a,b in [('0.1,10','0.0,10'),('0.2,10','0.05,10'),('0.1,10','-1,10'),
                    (',55,',',inf,'),(',55,',',NaN,'),(',55,',',1e999,'),
                    (',55,',',,'),(',0.4,',',0.41,'),('demo_slider','other'),
                    ('synthetic_step','second_trial'),(',synthetic\n',',real\n'),
                    ('elapsed_s','gain'),('measured_mm','unknown_col')]:
            changed = self.data.replace(a,b,1)
            self.assertNotEqual(changed,self.data)
            with self.subTest(change=b),self.assertRaises(ValueError):
                self.use(changed)

    def test_excluded_rows_still_checked(self):
        self.cfg['active'] = ['idle']
        self.cfg['columns']['state'] = 'stage'
        original = self.data.splitlines()
        modified = '\n'.join(s + (',stage' if i == 0 else ',run') for i,s in enumerate(original))
        with self.assertRaises(ValueError):
            self.use(modified)
        mixed = modified.replace(',run',',idle',1)
        self.assertEqual(self.use(mixed)['trials'][0]['n'], 1)
        with self.assertRaises(ValueError):
            self.use(mixed.replace(',55,0.4,',',55,0.8,'))

    def test_numeric_parameters(self):
        for key,value in [('device',''),('condition',''),('unit','m/s'),('limit',0),
                          ('limit',float('nan')),('allowed',[True]),('allowed',[.4,.4]),
                          ('allowed',[.1]),('synthetic',0),('precision',True)]:
            with self.subTest(field=key),patch.dict(self.cfg,{key:value}),self.assertRaises(ValueError):
                self.use()

    def test_bad_files(self):
        for name in ['../../unsafe.csv','secrets.csv','profiles/example/tokens.csv',
                     'profiles/example/id_rsa.csv','profiles/example/key.csv','x.log',
                     '/tmp/ab.csv','C:/ab.csv',r'\\server\folder\ab.csv','~/ab.csv',
                     'bad:stream.csv','https://example.org/file.csv','.env.csv']:
            self.record['file'] = name
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.use()

    def test_reject_bad_digest(self):
        self.record['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            self.use()

    def test_limits(self):
        for n in (0,25):
            self.cfg['trials'] = [self.record] * n
            with self.assertRaisesRegex(ValueError, '1 to 24'):
                self.use()

    def test_negative_limit_hit(self):
        row = self.use(self.data.replace(',55,',',-100,'))['trials'][0]
        self.assertEqual((row['hits'],row['peak']), (1,100))

    def test_distinct_trial_ids_and_files(self):
        for second in [dict(self.record,id='other'),
                       dict(self.record,file='profiles/example/b.csv')]:
            self.cfg['trials'] = [self.record,second]
            with self.assertRaises(ValueError):
                self.use()

    def test_condition_provenance_must_be_declared(self):
        del self.cfg['columns']['condition']
        with self.assertRaisesRegex(ValueError, 'condition'):
            self.use()

    def test_digestless_unknown_fields(self):
        self.cfg['unknown'] = []
        with self.assertRaises(ValueError):
            self.use()


if __name__ == '__main__':
    unittest.main()
