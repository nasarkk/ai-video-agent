#!/usr/bin/env python3
"""Telegram request/preview/approval subsystem. No publication code is included."""
from __future__ import annotations
import argparse
import fcntl
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
import urllib.parse

ROOT = Path(os.environ.get('AI_VIDEO_AGENT_HOME', Path(__file__).resolve().parent / 'data')).resolve()
DEFAULT_DB = ROOT / 'state' / 'telegram' / 'approval.sqlite3'
TOKEN_FILE = ROOT / 'config' / 'telegram-token'


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


class TelegramError(RuntimeError):
    pass


class BoundedConnect(http.client.HTTPSConnection):
    def connect(self):
        read_timeout=self.timeout
        self.timeout=min(5,read_timeout)
        super().connect()
        self.sock.settimeout(read_timeout)


class TelegramHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self,request):
        return self.do_open(BoundedConnect,request,context=self._context)


class Telegram:
    def __init__(self, token):
        if ':' not in token or any(c.isspace() for c in token):
            raise TelegramError('Invalid token format')
        self.token = token
        self.opener=urllib.request.build_opener(TelegramHTTPSHandler())

    def call(self, method, data=None, video=None):
        data = data or {}
        headers = {}
        if video:
            path = Path(video)
            if not 0 < path.stat().st_size < 49*1024*1024:
                raise TelegramError('Preview must be smaller than 49 MiB')
            boundary = secrets.token_hex(24)
            chunks = []
            for key, value in data.items():
                encoded = json.dumps(value) if isinstance(value, (dict, list, bool)) else str(value)
                chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{encoded}\r\n'.encode())
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="preview.mp4"\r\nContent-Type: video/mp4\r\n\r\n'.encode())
            chunks.extend([path.read_bytes(), f'\r\n--{boundary}--\r\n'.encode()])
            payload = b''.join(chunks)
            headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
        else:
            payload = json.dumps(data).encode()
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(f'https://api.telegram.org/bot{self.token}/{method}',
                                         data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=100 if video else 40) as r:
                response = json.load(r)
        except urllib.error.HTTPError as exc:
            raise TelegramError(f'Telegram HTTP {exc.code} during {method}; no automatic resend') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise TelegramError(f'Telegram connection failed during {method}; outcome may be unknown') from None
        if not response.get('ok'):
            raise TelegramError(f'Telegram rejected {method}')
        return response['result']

    def message(self, chat, text):
        return self.call('sendMessage', {'chat_id': chat, 'text': text[:4000]})

    def download_video(self,file_id,size):
        if not 0<size<=19*1024*1024:raise TelegramError('For this release, send videos smaller than 19 MiB')
        info=self.call('getFile',{'file_id':file_id})
        remote=info.get('file_path','')
        if not remote or remote.startswith('/') or '..' in remote.split('/') or '://' in remote:
            raise TelegramError('Telegram returned an unexpected file path')
        directory=ROOT/'assets/incoming';directory.mkdir(parents=True,exist_ok=True)
        path=directory/(secrets.token_hex(12)+'.mp4');partial=path.with_suffix('.partial')
        try:
            request=urllib.request.Request(f'https://api.telegram.org/file/bot{self.token}/{remote}')
            with self.opener.open(request,timeout=90) as response,partial.open('xb') as f:
                total=0
                while True:
                    chunk=response.read(256*1024)
                    if not chunk:break
                    total+=len(chunk)
                    if total>19*1024*1024:raise TelegramError('Video exceeds the supported upload size')
                    f.write(chunk)
            if b'ftyp' not in partial.read_bytes()[:32]:raise TelegramError('Send an MP4 video')
            partial.replace(path);path.chmod(0o444)
            return path
        except (urllib.error.URLError,TimeoutError,OSError):
            raise TelegramError('Video download failed; please retry the upload later') from None


class Store:
    def __init__(self, path=DEFAULT_DB):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        self.db = sqlite3.connect(str(path), timeout=20)
        os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS processed_updates(id INTEGER PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY,request_key TEXT UNIQUE,topic TEXT NOT NULL,
            state TEXT NOT NULL,created REAL NOT NULL,version INTEGER NOT NULL DEFAULT 0,
            video_path TEXT,sha256 TEXT,expires REAL,nonce_hash TEXT,
            message_id INTEGER,chat_id INTEGER,delivery TEXT,notes TEXT);
          CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY,job_id TEXT,version INTEGER,event TEXT,at REAL,
            UNIQUE(job_id,version,event));
        ''')
        columns={r[1] for r in self.db.execute('PRAGMA table_info(jobs)')}
        if 'source_path' not in columns:self.db.execute('ALTER TABLE jobs ADD COLUMN source_path TEXT')
        self.db.execute('''CREATE TABLE IF NOT EXISTS support_inbox(
            update_id INTEGER PRIMARY KEY,text TEXT NOT NULL,created REAL NOT NULL)''')
        self.db.commit()

    def get(self, key, default=None):
        row=self.db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return row[0] if row else default

    def set(self, key, value):
        self.db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                        (key,str(value))); self.db.commit()

    def owner(self):
        return self.get('owner_id')

    def is_owner(self, user, chat):
        return bool(self.owner()) and str(user)==self.owner() and str(chat)==self.get('owner_chat')

    def begin_pairing(self, code):
        self.set('pair_hash',token_hash(code)); self.set('pair_expires',time.time()+600)

    def pair(self, user, chat, code):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.owner() or user != chat or time.time()>float(self.get('pair_expires','0')):
                return False
            if not secrets.compare_digest(token_hash(code),self.get('pair_hash','')):
                return False
            for k,v in [('owner_id',user),('owner_chat',chat),('pair_hash',''),('pair_expires',0)]:
                self.db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(k,str(v)))
        return True

    def create(self, request_key, topic, source=None):
        if not topic.strip() or len(topic)>500: raise ValueError('Topic must be 1–500 characters')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO jobs(id,request_key,topic,state,created) VALUES(?,?,?,?,?)',
                            (secrets.token_hex(6),request_key,topic.strip(),'QUEUED',time.time()))
            if source:self.db.execute('UPDATE jobs SET source_path=COALESCE(source_path,?) WHERE request_key=?',(str(source),request_key))
        return dict(self.db.execute('SELECT * FROM jobs WHERE request_key=?',(request_key,)).fetchone())

    def job(self, job_id):
        row=self.db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
        return dict(row) if row else None

    def attach(self, job_id, path):
        path=Path(path).resolve(strict=True)
        if path.suffix.lower()!='.mp4' or not 0 < path.stat().st_size < 49*1024*1024:
            raise ValueError('Choose an MP4 smaller than 49 MiB')
        checksum=sha256(path)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            job=self.job(job_id)
            if not job or job['state'] in ('CANCELLED','REJECTED'):
                raise ValueError('Unknown or closed job')
            self.db.execute('''UPDATE jobs SET state='PENDING_REVIEW',version=version+1,
                video_path=?,sha256=?,expires=?,nonce_hash=NULL,message_id=NULL,
                delivery='pending',chat_id=NULL WHERE id=?''',
                (str(path),checksum,time.time()+86400,job_id))

    def decision(self, user, chat, message, job_id, nonce, action):
        if not self.is_owner(user,chat):return 'Not authorized'
        if action not in ('approve','changes','reject'):return 'Unknown action'
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            job=self.job(job_id)
            if not job or job['state']!='PENDING_REVIEW':return 'This version is already closed'
            if time.time()>job['expires']:
                self.db.execute("UPDATE jobs SET state='EXPIRED' WHERE id=?",(job_id,))
                return 'Approval expired'
            if job['message_id']!=message or job['chat_id']!=chat:return 'Message does not match this preview'
            if not job['nonce_hash'] or not secrets.compare_digest(token_hash(nonce),job['nonce_hash']):
                return 'This button is no longer valid'
            if not Path(job['video_path']).exists() or sha256(job['video_path'])!=job['sha256']:
                self.db.execute("UPDATE jobs SET state='NEEDS_ATTENTION' WHERE id=?",(job_id,))
                return 'Video changed; a new preview is required'
            state={'approve':'APPROVED_READY','changes':'CHANGES_REQUESTED','reject':'REJECTED'}[action]
            self.db.execute('UPDATE jobs SET state=?,nonce_hash=NULL WHERE id=?',(state,job_id))
            self.db.execute('INSERT OR IGNORE INTO events(job_id,version,event,at) VALUES(?,?,?,?)',
                            (job_id,job['version'],state,time.time()))
        return state

    def mark_update(self, update_id):
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO processed_updates VALUES(?)',(update_id,))
            self.db.execute("INSERT INTO settings VALUES('offset',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(update_id+1),))


def worker_status(store):
    heartbeat=float(store.get('worker_heartbeat','0'))
    return 'Render worker active.' if time.time()-heartbeat<30 else 'Render worker offline; requests wait for operator activation.'


HELP = ('Send an MP4 with an editing brief in its caption to queue an edit.\n'
        'Commands:\n/make <brief> — edit the latest uploaded video\n/status [job ID] — see status\n'
        '/changes <job ID> <feedback> — save requested revisions\n/cancel <job ID> — cancel an open request\n'
        'Use the buttons below an actual preview to approve, request changes or reject.\n'
        'Publishing is disabled. Completed edits arrive here for review. Cloud hosting and Drive integration are not enabled yet.')


def handle_update(api, store, update):
    uid=update['update_id']
    if store.db.execute('SELECT 1 FROM processed_updates WHERE id=?',(uid,)).fetchone():return
    callback=update.get('callback_query')
    if callback:
        msg=callback.get('message',{}); chat=msg.get('chat',{}).get('id'); user=callback.get('from',{}).get('id')
        parts=callback.get('data','').split(':')
        result='Invalid or inaccessible preview'
        if len(parts)==3:
            action,job_id,nonce=parts
            result=store.decision(user,chat,msg.get('message_id'),job_id,nonce,action)
        # Decisions are persisted first; notification failure never undoes approval or causes a second decision.
        try:api.call('answerCallbackQuery',{'callback_query_id':callback['id'],'text':result,'show_alert':True})
        except TelegramError:print('Decision saved; Telegram callback notification failed. Check /status.')
        if result in ('APPROVED_READY','CHANGES_REQUESTED','REJECTED'):
            try:
                api.call('editMessageReplyMarkup',{'chat_id':chat,'message_id':msg['message_id'],
                         'reply_markup':{'inline_keyboard':[]}})
                extra=' Publishing remains disabled.' if result=='APPROVED_READY' else ''
                if result=='CHANGES_REQUESTED':extra=f' Send /changes {job_id} followed by your feedback.'
                api.message(chat,f'Job {job_id}: {result}.{extra}')
            except TelegramError:print('Decision saved; summary notification failed. Check /status.')
        store.mark_update(uid);return
    msg=update.get('message',{});chat_data=msg.get('chat',{});chat=chat_data.get('id');user=msg.get('from',{}).get('id')
    text=msg.get('text','').strip()
    if chat_data.get('type')!='private' or not isinstance(user,int):
        store.mark_update(uid);return
    if text.startswith('/pair '):
        paired=store.pair(user,chat,text.split(' ',1)[1].strip())
        # Never disclose pairing state or bot controls to unpaired users.
        if paired:api.message(chat,'Paired successfully. Only this account can control approvals.\n'+HELP)
        store.mark_update(uid);return
    if not store.is_owner(user,chat):
        store.mark_update(uid);return
    upload=msg.get('video') or msg.get('document')
    if upload:
        if not 0<upload.get('file_size',0)<=19*1024*1024:
            api.message(chat,'Please send an MP4 smaller than 19 MiB for this release.');store.mark_update(uid);return
        if store.db.execute("SELECT count(*) FROM jobs WHERE state IN ('QUEUED','ANALYZING','PLANNING','RENDERING','REVIEWING')").fetchone()[0]>=5:
            api.message(chat,'The render queue is full. Wait for a current job to finish.');store.mark_update(uid);return
        path=api.download_video(upload['file_id'],upload.get('file_size',0))
        store.set('latest_source',path)
        brief=msg.get('caption','').strip() or 'Create a clean, professionally paced edit with a strong opening. Preserve the original audio.'
        job=store.create(f'telegram:{uid}',brief[:500],source=path)
        api.message(chat,f'Video received. Job {job["id"]} is queued. Use /status to follow it. Publishing stays disabled.\n'+worker_status(store))
        store.mark_update(uid);return
    command,_,arg=text.partition(' ');command=command.split('@')[0].lower()
    if text.lower().startswith('make video:'):
        command='/make';arg=text.split(':',1)[1].strip()
    if command in ('/start','/help'):api.message(chat,HELP)
    elif command=='/make':
        if not arg or len(arg)>500:api.message(chat,'Use /make followed by a topic (up to 500 characters).')
        else:
            source=store.get('latest_source') or os.environ.get('AI_VIDEO_DEFAULT_SOURCE','')
            if not source:
                api.message(chat,'Send an MP4 first, with your editing brief in the caption.');store.mark_update(uid);return
            job=store.create(f'telegram:{uid}',arg,source=source)
            api.message(chat,f'Request saved: {job["id"]}\nStatus: {job["state"]}\n'+worker_status(store))
    elif command=='/status':
        if arg:
            job=store.job(arg.strip());rows=[job] if job else []
        else:rows=[dict(r) for r in store.db.execute('SELECT * FROM jobs ORDER BY created DESC LIMIT 8')]
        api.message(chat,worker_status(store)+'\n'+('\n'.join(f'{r["id"]} · v{r["version"]} · {r["state"]}' for r in rows) or 'No matching requests.'))
    elif command=='/changes':
        job_id,_,notes=arg.partition(' ');job=store.job(job_id)
        if not job or job['state']!='CHANGES_REQUESTED' or not notes.strip():
            api.message(chat,'First press Request changes on a preview, then /changes <job ID> <feedback>.')
        else:
            with store.db:store.db.execute('UPDATE jobs SET notes=? WHERE id=?',(notes[:2000],job_id))
            api.message(chat,f'Feedback saved for {job_id}. No new render has been started.')
    elif command=='/cancel':
        with store.db:
            changed=store.db.execute("UPDATE jobs SET state='CANCELLED',nonce_hash=NULL WHERE id=? AND state IN ('QUEUED','ANALYZING','PLANNING','RENDERING','REVIEWING','PENDING_REVIEW','CHANGES_REQUESTED','EXPIRED','APPROVED_READY')",(arg.strip(),)).rowcount
        api.message(chat,'Request cancelled.' if changed else 'No cancellable request found.')
    else:
        if text and not text.startswith('/'):
            with store.db:store.db.execute('INSERT OR IGNORE INTO support_inbox VALUES(?,?,?)',(uid,text[:4000],time.time()))
            api.message(chat,'Message saved for setup support. To request an edit, send a video with a brief or use /make after a video.')
        else:api.message(chat,HELP)
    store.mark_update(uid)


def deliver_previews(api, store):
    if not store.owner():return
    rows=store.db.execute("SELECT * FROM jobs WHERE state='PENDING_REVIEW' AND delivery='pending'").fetchall()
    for raw in rows:
        job=dict(raw)
        if time.time()>job['expires']:
            with store.db:store.db.execute("UPDATE jobs SET state='EXPIRED' WHERE id=?",(job['id'],))
            continue
        if not Path(job['video_path']).is_file() or sha256(job['video_path'])!=job['sha256']:
            with store.db:store.db.execute("UPDATE jobs SET state='NEEDS_ATTENTION' WHERE id=?",(job['id'],))
            continue
        nonce=secrets.token_hex(8);chat=int(store.get('owner_chat'))
        buttons=[[{'text':'Approve preview','callback_data':f'approve:{job["id"]}:{nonce}'},
                  {'text':'Request changes','callback_data':f'changes:{job["id"]}:{nonce}'}],
                 [{'text':'Reject','callback_data':f'reject:{job["id"]}:{nonce}'}]]
        with store.db:
            claimed=store.db.execute("UPDATE jobs SET delivery='sending',nonce_hash=?,chat_id=? WHERE id=? AND version=? AND delivery='pending'",
                                    (token_hash(nonce),chat,job['id'],job['version'])).rowcount
        if not claimed:continue
        try:
            result=api.call('sendVideo',{'chat_id':chat,'caption':f'Preview {job["id"]} · version {job["version"]}\n{job["topic"][:400]}\nSHA-256: {job["sha256"][:12]}\nApproval expires in 24 hours. Publishing is disabled.',
                            'supports_streaming':True,'reply_markup':{'inline_keyboard':buttons}},video=job['video_path'])
            with store.db:store.db.execute("UPDATE jobs SET delivery='sent',message_id=? WHERE id=? AND version=?",
                                          (result['message_id'],job['id'],job['version']))
        except TelegramError:
            with store.db:store.db.execute("UPDATE jobs SET delivery='unknown',nonce_hash=NULL WHERE id=? AND version=?",(job['id'],job['version']))
            print(f'Preview delivery uncertain for {job["id"]}; inspect Telegram, then attach a fresh version if needed. No automatic resend.')


def read_token():
    token=os.environ.get('TELEGRAM_BOT_TOKEN','').strip()
    if not token and TOKEN_FILE.exists():
        if TOKEN_FILE.stat().st_mode & 0o077:raise TelegramError('Token file permissions must be 600')
        token=TOKEN_FILE.read_text().strip()
    if not token:raise TelegramError('Run setup first to enter the bot token locally')
    return token


def setup():
    token=getpass.getpass('Paste the BotFather token here (hidden): ').strip()
    api=Telegram(token);me=api.call('getMe');webhook=api.call('getWebhookInfo')
    if webhook.get('url'):raise TelegramError('This bot already has a webhook. Use a dedicated bot; existing webhook was not changed.')
    TOKEN_FILE.parent.mkdir(parents=True,exist_ok=True)
    if TOKEN_FILE.exists():raise TelegramError('Token already configured; existing credential was preserved')
    fd=os.open(TOKEN_FILE,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:f.write(token+'\n')
    print(f'Connected to @{me["username"]}. Token saved locally with private permissions.')
    print('Next, run the bot and enter the pairing command it prints into your bot chat.')


def run(db_path):
    api=Telegram(read_token());me=api.call('getMe')
    if api.call('getWebhookInfo').get('url'):
        raise TelegramError('An active webhook exists. Polling stopped; no webhook was deleted.')
    store=Store(db_path)
    lock=Path(db_path).with_suffix('.lock').open('w')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise TelegramError('Another approval bot process is already running') from None
    # In-flight sends from a previous process have unknown external outcomes.
    with store.db:store.db.execute("UPDATE jobs SET delivery='unknown',nonce_hash=NULL WHERE delivery='sending'")
    if not store.owner():
        code=secrets.token_urlsafe(12);store.begin_pairing(code)
        print(f'Open https://t.me/{me["username"]} and send this within 10 minutes:\n/pair {code}',flush=True)
    print('Polling started. Keep this process running. Publishing is disabled.',flush=True)
    consecutive_failures=0
    while True:
        try:
            deliver_previews(api,store)
            updates=api.call('getUpdates',{'offset':int(store.get('offset','0')),'timeout':20,
                            'allowed_updates':['message','callback_query']})
            for update in updates:handle_update(api,store,update)
            consecutive_failures=0
        except TelegramError:
            consecutive_failures+=1
            print('Telegram request failed; committed requests and decisions remain saved.',flush=True)
            if consecutive_failures>=2:raise TelegramError('Two consecutive failures. Stopped for inspection; rerun after resolving connectivity.') from None
            time.sleep(2)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=DEFAULT_DB)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('setup');sub.add_parser('run');sub.add_parser('jobs')
    p=sub.add_parser('preview');p.add_argument('--job',required=True);p.add_argument('--file',required=True,type=Path)
    args=parser.parse_args()
    if args.command=='setup':setup()
    elif args.command=='run':run(args.db)
    elif args.command=='preview':
        store=Store(args.db);store.attach(args.job,args.file)
        print('Preview queued. The running bot will upload it and show approval buttons.')
    elif args.command=='jobs':
        store=Store(args.db)
        print(json.dumps([dict(row) for row in store.db.execute('SELECT id,topic,state,version,delivery,notes FROM jobs ORDER BY created DESC')],indent=2))


if __name__=='__main__':
    try:main()
    except KeyboardInterrupt:print('\nStopped. Requests and decisions remain saved.')
    except (TelegramError,ValueError,FileNotFoundError) as exc:raise SystemExit(str(exc)) from None
