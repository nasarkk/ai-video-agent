"""Single durable render worker. Only declared media operations are executed."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import time
from agents import Agents
from media import inspect_media,validate_plan,compose,digest,exclude_black_frames
from telegram_bot import Store,ROOT,DEFAULT_DB,Telegram,read_token


def init_pipeline(store):
    store.db.execute('''CREATE TABLE IF NOT EXISTS pipeline(
        job_id TEXT PRIMARY KEY,source TEXT NOT NULL,stage TEXT NOT NULL,
        updated REAL NOT NULL,error TEXT,notified INTEGER DEFAULT 0)''');store.db.commit()


def target_seconds(brief,duration):
    match=re.search(r'\b(\d{1,2})\s*[- ]?(?:seconds?|secs?)\b',brief,re.I)
    requested=int(match.group(1)) if match else 30
    return min(max(3,requested),60,max(2,int(duration*.85)))


def process_job(store,job,agents=None):
    job_id=job['id'];work=ROOT/'jobs'/job_id;work.mkdir(parents=True,exist_ok=True)
    init_pipeline(store)
    pipeline=store.db.execute('SELECT * FROM pipeline WHERE job_id=?',(job_id,)).fetchone()
    source=Path(pipeline['source'] if pipeline else (job.get('source_path') or os.environ.get('AI_VIDEO_DEFAULT_SOURCE',''))).resolve()
    if not str(job.get('source_path') or os.environ.get('AI_VIDEO_DEFAULT_SOURCE','')) and not pipeline:
        raise ValueError('Send a video to the bot before requesting an edit')
    if not source.is_file():raise ValueError('Source video is unavailable')
    if source.stat().st_size>150*1024*1024:raise ValueError('Source exceeds pilot size limit')
    with store.db:
        store.db.execute('INSERT OR IGNORE INTO pipeline VALUES(?,?,?,?,NULL,0)',(job_id,str(source),'queued',time.time()))
    def stage(name):
        current=store.job(job_id)
        if current['state']=='CANCELLED':raise InterruptedError('Request was cancelled')
        with store.db:
            store.db.execute('UPDATE pipeline SET stage=?,updated=? WHERE job_id=?',(name,time.time(),job_id))
            changed=store.db.execute("UPDATE jobs SET state=? WHERE id=? AND state!='CANCELLED'",(name.upper(),job_id)).rowcount
            if not changed:raise InterruptedError('Request was cancelled')
    stage('analyzing')
    analysis_file=work/'analysis.json'
    if analysis_file.exists() and json.loads(analysis_file.read_text()).get('analysis_version')==2:
        analysis=json.loads(analysis_file.read_text())
        if digest(source)!=analysis['sha256']:raise ValueError('Source changed; submit a new job')
    else:analysis=inspect_media(source,work)
    target=target_seconds(job['topic'],analysis['duration'])
    agents=agents or Agents(ROOT)
    stage('planning')
    plan_file=work/'edit-plan.json'
    if plan_file.exists():plan=json.loads(plan_file.read_text())
    else:
        candidate_file=work/'director-candidate.json'
        if candidate_file.exists():plan=json.loads(candidate_file.read_text())
        else:
            plan=agents.direct(job['topic'],analysis,target,work)
            candidate_file.write_text(json.dumps(plan,indent=2))
        plan=exclude_black_frames(plan,analysis,target)
        plan_file.write_text(json.dumps(plan,indent=2))
    stage('rendering')
    final=work/'preview.mp4';report_file=work/'render-verification.json'
    if final.exists() and report_file.exists():
        report=json.loads(report_file.read_text())
        if digest(final)!=report['output_sha256']:raise ValueError('Cached render checksum changed')
    else:final,report=compose(source,plan,analysis,target,work)
    stage('reviewing')
    review_file=work/'creative-review.json'
    if review_file.exists():review=json.loads(review_file.read_text())
    else:
        output_info=inspect_media(final,work/'output-review',label='OUTPUT')
        review=agents.review(job['topic'],plan,work/'output-review/contact-sheet.jpg',work)
        review_file.write_text(json.dumps(review,indent=2))
    if review.get('blocking'):raise ValueError('Visual reviewer flagged a blocking issue; operator inspection needed')
    if store.job(job_id)['state']=='CANCELLED':return
    store.attach(job_id,final)
    with store.db:store.db.execute("UPDATE pipeline SET stage='preview_ready',updated=? WHERE job_id=?",(time.time(),job_id))
    return {'job_id':job_id,'preview':str(final),'review':review,'report':report}


def run(once=False):
    os.umask(0o077);ROOT.mkdir(parents=True,exist_ok=True)
    store=Store();init_pipeline(store)
    lock=(ROOT/'state/telegram/worker.lock').open('w')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise SystemExit('Another render worker is already running')
    print('Render worker active; completed videos require Telegram review. Publishing is disabled.',flush=True)
    while True:
        store.set('worker_heartbeat',time.time())
        rows=store.db.execute("SELECT * FROM jobs WHERE state IN ('QUEUED','ANALYZING','PLANNING','RENDERING','REVIEWING') ORDER BY created LIMIT 1").fetchall()
        for raw in rows:
            job=dict(raw)
            try:
                if shutil.disk_usage(ROOT).free<1024**3:raise ValueError('Less than 1 GiB free disk; new renders stopped')
                result=process_job(store,job)
                print(json.dumps({'job_id':job['id'],'stage':'preview_ready' if result else 'cancelled'}),flush=True)
            except InterruptedError:print('Cancelled job stopped at its next checkpoint.',flush=True)
            except Exception as exc:
                if store.job(job['id'])['state']=='CANCELLED':
                    print('Cancelled job preserved; no error notification sent.',flush=True);continue
                # Never log raw provider response bodies, credentials or API URLs.
                reason=str(exc) if isinstance(exc,(ValueError,RuntimeError)) else type(exc).__name__
                reason=reason[:240]
                with store.db:
                    store.db.execute("UPDATE jobs SET state='NEEDS_ATTENTION',notes=? WHERE id=? AND state!='CANCELLED'",(reason,job['id']))
                    store.db.execute('UPDATE pipeline SET error=?,stage=?,updated=? WHERE job_id=?',(reason,'needs_attention',time.time(),job['id']))
                try:
                    if store.owner():Telegram(read_token()).message(int(store.get('owner_chat')),f'Video job {job["id"]} needs attention: {reason}. No publication occurred.')
                except Exception:pass
                print(json.dumps({'job_id':job['id'],'stage':'needs_attention','reason':reason}),flush=True)
        if once:return
        time.sleep(2)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--once',action='store_true');args=parser.parse_args()
    try:run(args.once)
    except KeyboardInterrupt:print('Worker stopped; checkpoints preserved.')
