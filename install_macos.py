"""Install this checked-out release as reversible user launch agents (no secrets in plist)."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys

p=argparse.ArgumentParser();p.add_argument('--home',type=Path,required=True);p.add_argument('--stop',action='store_true');p.add_argument('--component',choices=['bot','worker','both'],default='both');a=p.parse_args()
root=a.home.resolve();release=Path(__file__).resolve().parent
agents=Path.home()/'Library/LaunchAgents';agents.mkdir(parents=True,exist_ok=True)
logs=root/'logs';logs.mkdir(parents=True,exist_ok=True);logs.chmod(0o700)
domain=f'gui/{os.getuid()}'
for role,script,extra in [('bot','telegram_bot.py',['run']),('worker','worker.py',[])]:
    if a.component not in ('both',role):continue
    label=f'local.ai-video-agent.{role}';target=agents/f'{label}.plist'
    if a.stop:
        subprocess.run(['launchctl','bootout',f'{domain}/{label}'],check=False,capture_output=True)
        print(f'Stopped {label}; configuration and data retained.');continue
    existing=subprocess.run(['launchctl','print',f'{domain}/{label}'],capture_output=True)
    if existing.returncode==0:raise SystemExit(f'{label} already loaded; stop it before replacing the release')
    config={'Label':label,'ProgramArguments':[sys.executable,str(release/script),*extra],
        'WorkingDirectory':str(release),'EnvironmentVariables':{'AI_VIDEO_AGENT_HOME':str(root),'PYTHONUNBUFFERED':'1'},
        'RunAtLoad':True,'Umask':63,
        'StandardOutPath':str(logs/f'{role}.log'),'StandardErrorPath':str(logs/f'{role}-error.log')}
    # No unconditional restart: provider/network failures stay stopped for operator inspection.
    with target.open('wb') as f:plistlib.dump(config,f)
    target.chmod(0o600)
    subprocess.run(['launchctl','bootstrap',domain,str(target)],check=True)
    print(f'Loaded {label}. Starts at user login; Mac must remain awake.')
