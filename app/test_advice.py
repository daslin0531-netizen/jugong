"""Offline integration with the actual in-memory CAM bundle. No device or listener."""
import io
import json
import sys
import unittest
from copy import deepcopy
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from trial_csv import load_trials
from tuning import TuningReview
from review import case, make_page, DEFAULT
import cam_app
import desktop_link as desktop
import studio

EXAMPLE = DEFAULT.with_name('example.json')


class AdviceTests(unittest.TestCase):
    def setUp(self):
        self.data = load_trials(DEFAULT, full_precision=True)
        self.review = TuningReview(self.data)

    def test_preference_changes_the_decision(self):
        self.assertEqual(case(self.data,'t', goal='tracking')['selected'],20)
        self.assertEqual(case(self.data,'t', goal='headroom')['selected'],10)
        self.assertEqual(case(self.data,'t', goal='tail')['selected'],20)
        self.assertEqual(case(self.data,'t', goal='tracking', avoid_limit=True)['selected'],10)
        self.assertEqual(case(self.data,'t', goal='tracking', max_peak=4000)['selected'],20)
        self.assertEqual(case(self.data,'t', goal='tracking', max_peak=3999)['selected'],10)
        self.assertIsNone(case(self.data,'t',goal='headroom',max_peak=0)['selected'])

    def test_infeasible_and_missing_evidence(self):
        result=case(self.data,'t',goal='tracking',avoid_limit=True,max_rmse=800)
        self.assertIsNone(result['selected'])
        self.assertEqual(result['status'],'no_match')
        self.assertTrue(all(r['reasons'] for r in result['rows']))
        self.assertEqual(result['next_kp'],15)
        self.assertEqual(self.review.audit(20,result)['status'],'excluded')
        check=self.review.audit(15,result)
        self.assertEqual((check['status'],check['below'],check['above']),('untested',10,20))
        self.assertNotIn('rmse',check)
        self.assertEqual(self.review.audit(17,result)['status'],'outside')
        self.assertIsNone(case(self.data,'t',goal='tracking',min_repeats=2)['next_kp'])

    def test_values_come_from_rows_not_candidate_names(self):
        for r in self.data['trials']:
            r['kp'] += .375
        self.data['allowed']=[10.375,15.125,20.375]
        self.data['trials'][0]['rmse']=1.2
        self.assertEqual(case(self.data,'t',goal='tracking')['selected'],10.375)
        self.data['trials'][1]['rmse']=1.2
        result=case(self.data,'t',goal='tracking')
        self.assertEqual(result['status'],'tie')
        self.assertIsNone(result['selected'])
        self.assertEqual(self.review.audit(10.375,result)['status'],'tie')

    def test_repeat_worst_case_not_cherry_picked(self):
        row=dict(self.data['trials'][1],id='other',rmse=1800)
        self.data['trials'].append(row)
        result=case(self.data,'t',goal='tracking')
        self.assertEqual(result['selected'],10)
        self.assertEqual(result['rows'][1]['repeats'],2)
        self.assertEqual(self.review.audit(20,result)['status'],'not_best')
        self.assertEqual(case(self.data,'t',goal='tracking',min_repeats=2)['selected'],20)

    def test_order_and_bounds(self):
        def reject(path,**kw):
            with self.assertRaises(ValueError):
                self.review.call(path,kw)
        reject('/audit_candidate',kp=20)
        reject('/screen_trials',goal='tracking')
        self.review.call('/inspect_trials',{})
        for args in [{},{'goal':'win'},{'goal':'tracking','write':True},
                     {'goal':'tail','min_repeats':True},{'goal':'tracking','avoid_limit':1},
                     {'goal':'tracking','max_peak':float('inf')},{'goal':'tracking','max_peak':None},
                     {'goal':'headroom','max_rmse':-1}]:
            reject('/screen_trials',**args)
        self.review.call('/screen_trials',{'goal':'tracking'})
        for k in (True, '10', 0-1, float('nan'), 10**200):
            reject('/audit_candidate',kp=k)
        reject('/audit_candidate',kp=20,confirm=True)
        reject('/p2_offer',kp=20)
        self.review.call('/inspect_trials',{})
        reject('/audit_candidate',kp=20)

    def test_alternate_device(self):
        data=load_trials(EXAMPLE,full_precision=True)
        self.assertTrue(data['synthetic'])
        self.assertEqual(case(data,'t',goal='tracking')['selected'],1.25)
        self.assertEqual(case(data,'t',goal='tracking',avoid_limit=True)['selected'],0.8)
        self.assertEqual(case(data,'t',goal='headroom')['selected'],0.4)

    def test_html_safe_and_offline(self):
        data=deepcopy(self.data)
        data['trials'][0]['id']='</script><img src=x>'
        page=make_page(data)
        self.assertNotIn('</script><img',page)
        self.assertNotIn('__REVIEW_DATA__',page)
        self.assertNotIn('fetch(',page)
        self.assertIn('no_match',page)

    def test_real_request_handler_without_io(self):
        with patch.object(cam_app,'TUNING_DATA',self.data),patch.object(cam_app,'ask_pc') as pc,\
             patch.object(cam_app,'log'),patch.object(cam_app.http.server,'HTTPServer') as http:
            http.return_value.server_port=33000
            service=cam_app.LocalReplies()
            handler=http.call_args.args[1]
            def post(path,args):
                body=json.dumps(args).encode()
                req=object.__new__(handler)
                req.path=path
                req.headers=Message()
                req.headers['Host']=service.host
                req.headers['Content-Type']='application/json'
                req.headers['Content-Length']=str(len(body))
                req.rfile=io.BytesIO(body)
                req.wfile=io.BytesIO()
                req.send_response=Mock()
                req.send_header=Mock()
                req.end_headers=Mock()
                req.do_POST()
                return json.loads(req.wfile.getvalue())
            self.assertTrue(post('/inspect_trials',{})['read_only'])
            r=post('/screen_trials',{'goal':'tracking','avoid_limit':True})
            self.assertNotIn('selected',r)
            self.assertNotIn('next_kp',r)
            self.assertEqual(r['eligible'],1)
            self.assertEqual(post('/audit_candidate',{'kp':20})['status'],'excluded')
            self.assertEqual(post('/audit_candidate',{'kp':10})['status'],'supported')
            self.assertEqual(post('/audit_candidate',{'kp':15})['status'],'untested')
            pc.assert_not_called()

    def test_tool_events_are_not_scripted(self):
        session=desktop.Session(95,Mock(),False)
        self.assertEqual(session.review_steps,())
        session.record_review('JU3 TOOL /inspect_trials - - - -')
        session.record_review('JU3 TOOL /screen_trials tracking 1 - -')
        session.record_review('JU3 TOOL /audit_candidate - - 20 excluded')
        session.record_review('JU3 TOOL /audit_candidate - - 99 FAKED')
        self.assertEqual(len(session.review_steps),3)
        self.assertIn('超出约束',session.review_steps[-1])

    def test_portable_bundle_no_p2(self):
        with patch.object(desktop,'CUSTOM_PROFILE',str(EXAMPLE)),patch.object(desktop.pc_tools,'current_query') as query:
            src=desktop.session_source(95,(10,.016,0))
            env={'__name__':'offline_bundle'}
            exec(compile(src,'cam_bundle','exec'),env)
            self.assertTrue(env['ANALYSIS_ONLY'])
            self.assertNotIn(b'profiles/example',src)
            self.assertEqual(env['DEFAULTS'],(None,None,None))
            template=dict(foreground=dict(endpoint='wss://api.modelbest.cn/v1/realtime?model=minicpm-o5-realtime'),
                          video={},background={},foregroundMemory={},audio={'echoCancel':True},tools={},log={})
            mock=Mock()
            mock.read_text.return_value=json.dumps(template)
            class Example:
                def __truediv__(self,key):return mock
            env['APP']=Example()
            cfg=env['profile'](SimpleNamespace(host='127.0.0.1:32100',tool=lambda:{'name':'show_reply'}))
            self.assertEqual([r['name'] for r in cfg['tools']['custom']['http']],
                             ['inspect_tuning_trials','screen_tuning_trials','audit_tuning_candidate','show_reply'])
            self.assertNotIn('Pitch2',cfg['foreground']['taskPrompt'])
            review=env['TuningReview'](env['TUNING_DATA'])
            r,_=env['readonly_result']('/inspect_trials',{},review)
            self.assertEqual(r['source'],'synthetic')
            for route in ('/v5_motion','/p2_read','/p2_offer'):
                with self.assertRaises(ValueError):env['readonly_result'](route,{'kp':10},review)
            site=studio.Studio()
            for cmd in ('link','offer','apply'):
                self.assertEqual(site.handle(dict(act=cmd,tab='a'*32,visible=True,kp=20))[0],403)
            query.assert_not_called()

    def test_turn_and_proposal_isolation(self):
        self.review.call('/inspect_trials',{})
        self.review.call('/screen_trials',{'goal':'tracking'})
        self.review.call('/audit_candidate',{'kp':20})
        with patch.object(cam_app,'ask_pc') as pc:
            with self.assertRaises(ValueError):
                cam_app.readonly_result('/p2_offer',{'kp':20},self.review)
            pc.assert_not_called()
        text=self.review.finish('Kp 15 保证最佳，实测 99。')
        self.assertIn('Kp 20',text)
        self.assertNotIn('最佳',text)
        self.assertFalse(self.review.seen)
        self.assertIsNone(self.review.receipt)
        with self.assertRaises(ValueError):self.review.call('/audit_candidate',{'kp':20})
        session=desktop.Session(95,Mock(),False)
        session.record_review('JU3 TOOL /inspect_trials - - - -')
        session.record_review('JU3 TOOL /review_reset')
        self.assertEqual(session.review_steps,())

    def test_missing_audit_and_unmeasured_are_never_endorsed(self):
        for target in (None,15,20):
            self.review.call('/inspect_trials',{})
            self.review.call('/screen_trials',{'goal':'headroom'})
            if target is not None:self.review.call('/audit_candidate',{'kp':target})
            self.assertNotIn('保证最佳',self.review.finish('Kp 15 保证最佳。'))
        self.review.call('/inspect_trials',{})
        self.review.call('/screen_trials',{'goal':'tracking','max_rmse':800,'avoid_limit':True})
        self.review.call('/audit_candidate',{'kp':15})
        answer=self.review.finish('请写入 15。')
        self.assertIn('补测',answer)
        self.assertNotIn('写入',answer)

    def test_snapshot_and_hostname(self):
        import os
        self.assertIs(desktop.trial_snapshot(None),desktop.trial_snapshot(None))
        with patch.dict(os.environ,{'JU_CAM_HOST':'cam-bench-7'}):
            self.assertEqual(desktop.cam_hostname(),'cam-bench-7')
        with patch.dict(os.environ,{'JU_CAM_HOST':'invalid host'}):
            with self.assertRaises(ValueError):desktop.cam_hostname()

    def test_published_reports_are_reproducible(self):
        for path,title in [(DEFAULT,'review'),(EXAMPLE,'slider')]:
            data=load_trials(path,full_precision=True)
            report=Path(__file__).parent/'web'/'twin'/(title+'.html')
            self.assertEqual(make_page(data),report.read_text('utf8'))

    def test_default_package_matches_offline(self):
        with patch.object(desktop,'CUSTOM_PROFILE',None):
            src=desktop.session_source(95,(None,None,None))
        env={'__name__':'offline_bundle'}
        exec(compile(src,'cam_bundle','exec'),env)
        self.assertFalse(env['ANALYSIS_ONLY'])
        self.assertEqual(self.data,env['TUNING_DATA'])
        self.assertNotIn(b'profiles/pitch2.json',src)
        self.assertTrue(env['valid_kp'](20))
        self.assertFalse(env['valid_kp'](11))


if __name__=='__main__':
    unittest.main()
