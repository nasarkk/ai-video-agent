import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import imageio_ffmpeg
from agents import AgentError,Agents
from media import inspect_media,validate_plan,compose,exclude_black_frames
from telegram_bot import Store
import worker


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.analysis={'duration':10,'black_intervals':[{'in':5,'out':5.5}]}
        self.plan={'segments':[{'in':.2,'out':3,'transition':'cut'}],'color':{'contrast':1.02,'saturation':1.02}}
    def test_valid_plan(self):self.assertEqual(validate_plan(self.plan,self.analysis,3),2.8)
    def test_no_model_code_or_filter_injection(self):
        p=copy.deepcopy(self.plan);p['segments'][0]['transition']='fade;movie=https://attacker.test'
        with self.assertRaises(ValueError):validate_plan(p,self.analysis,3)
    def test_bad_times_and_nan(self):
        for value in [float('nan'),float('inf'),True,'1; shell']:
            p=copy.deepcopy(self.plan);p['segments'][0]['in']=value
            with self.assertRaises(ValueError):validate_plan(p,self.analysis,3)
    def test_black_flash_excluded(self):
        p=copy.deepcopy(self.plan);p['segments'][0]['in']=4;p['segments'][0]['out']=6
        with self.assertRaises(ValueError):validate_plan(p,self.analysis,3)
    def test_black_ranges_subtracted_without_new_ai_call(self):
        p=copy.deepcopy(self.plan);p['segments']=[{'in':3,'out':8,'transition':'cut'}]
        cleaned=exclude_black_frames(p,self.analysis,5)
        self.assertEqual([(x['in'],x['out']) for x in cleaned['segments']],[(3,4.95),(5.55,8)])
        self.assertEqual(p['segments'][0]['out'],8)
        validate_plan(cleaned,self.analysis,5)
    def test_overstrong_color_rejected(self):
        p=copy.deepcopy(self.plan);p['color']['contrast']=5
        with self.assertRaises(ValueError):validate_plan(p,self.analysis,3)
    def test_duration_bounds(self):
        with self.assertRaises(ValueError):validate_plan(self.plan,self.analysis,20)
    def test_target_is_bounded(self):
        self.assertEqual(worker.target_seconds('12-second travel video',43),12)
        self.assertLessEqual(worker.target_seconds('99 seconds',180),60)


class FakeAgents:
    def __init__(self):self.direct_calls=0;self.review_calls=0
    def direct(self,*args):
        self.direct_calls+=1
        return {'title':'Fixture edit','segments':[{'in':.2,'out':2.2,'transition':'cut'}],'color':{'contrast':1,'saturation':1}}
    def review(self,*args):
        self.review_calls+=1
        return {'score':8,'blocking':False,'notes':['Synthetic test frames'],'limits':'Fake provider for local testing'}


class RenderIntegrationTests(unittest.TestCase):
    def test_real_render_checkpoint_and_approval_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source.mp4'
            r=subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-hide_banner','-loglevel','error','-y',
                '-f','lavfi','-i','testsrc2=size=160x284:rate=30','-f','lavfi','-i','sine=frequency=440:sample_rate=48000',
                '-t','3','-c:v','libx264','-c:a','aac','-pix_fmt','yuv420p',str(source)],capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stderr)
            store=Store(root/'state/telegram/approval.sqlite3')
            job=store.create('fixture','2-second test',source=source);agents=FakeAgents()
            with patch.object(worker,'ROOT',root):
                result=worker.process_job(store,job,agents=agents)
                self.assertTrue(Path(result['preview']).exists())
                self.assertEqual(store.job(job['id'])['state'],'PENDING_REVIEW')
                self.assertEqual(result['report']['full_decode'],'passed')
                # Simulate restart before handoff: paid planner/reviewer results are reused.
                with store.db:store.db.execute("UPDATE jobs SET state='REVIEWING' WHERE id=?",(job['id'],))
                worker.process_job(store,store.job(job['id']),agents=agents)
                self.assertEqual(agents.direct_calls,1);self.assertEqual(agents.review_calls,1)
                # Exercise the actual multi-shot dissolve/audio graph, not only a one-shot encode.
                analysis=json.loads((root/'jobs'/job['id']/'analysis.json').read_text())
                dissolve_plan={'segments':[{'in':.2,'out':1.7,'transition':'cut'},
                    {'in':1.8,'out':2.9,'transition':'dissolve'}], 'color':{'contrast':1,'saturation':1}}
                second=root/'dissolve';second.mkdir()
                path,check=compose(source,dissolve_plan,analysis,3,second)
                self.assertTrue(path.exists());self.assertEqual(check['full_decode'],'passed')
            store.db.close()


if __name__=='__main__':unittest.main()
