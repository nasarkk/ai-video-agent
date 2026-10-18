"""Bounded media analysis and a declarative FFmpeg composer; no model code execution."""
from __future__ import annotations
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
import imageio_ffmpeg
import numpy as np
from PIL import Image,ImageDraw
from moviepy import VideoFileClip


def digest(path):
    result=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):result.update(chunk)
    return result.hexdigest()


def ffmpeg(args,log,timeout=900):
    result=subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-hide_banner','-nostdin',*args],
                          capture_output=True,text=True,timeout=timeout)
    Path(log).write_text(result.stderr)
    if result.returncode:raise RuntimeError('Media processing failed; inspect the private job log')
    return result.stderr


def inspect_media(path,work,label="SOURCE"):
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    with VideoFileClip(str(path)) as video:
        if not 1<=video.duration<=180:raise ValueError('Source must be 1–180 seconds')
        if max(video.size)>4096:raise ValueError('Source resolution exceeds pilot limit')
        info={'duration':video.duration,'width':video.w,'height':video.h,'fps':video.fps,
              'has_audio':video.audio is not None,'sha256':digest(path)}
        frames=[]
        for index,t in enumerate(np.linspace(.1,max(.1,video.duration-.2),16)):
            frame=Image.fromarray(video.get_frame(float(t)));frame.thumbnail((230,260))
            frames.append((float(t),frame))
        sheet=Image.new('RGB',(960,1160),'#111820');draw=ImageDraw.Draw(sheet)
        for index,(t,frame) in enumerate(frames):
            x=(index%4)*240+(240-frame.width)//2;y=(index//4)*290+26
            sheet.paste(frame,(x,y));draw.text(((index%4)*240+8,y-20),f'{label} {t:.2f}s',fill='white')
        sheet.save(work/'contact-sheet.jpg',quality=86)
    log=ffmpeg(['-i',str(path),'-vf','blackdetect=d=0.03:pix_th=0.10','-an','-f','null','-'],work/'analysis.log')
    info['black_intervals']=[{'in':float(a),'out':float(b)} for a,b in
        re.findall(r'black_start:([\d.]+) black_end:([\d.]+)',log)]
    info['analysis_version']=2
    (work/'analysis.json').write_text(json.dumps(info,indent=2))
    return info


def validate_plan(plan,info,target):
    segments=plan.get('segments')
    if not isinstance(segments,list) or not 1<=len(segments)<=12:raise ValueError('Expected 1–12 shots')
    total=0.0
    for index,shot in enumerate(segments):
        a,b=shot.get('in'),shot.get('out')
        if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in [a,b]):
            raise ValueError('Shot times must be finite numbers')
        if not 0<=a<b<=info['duration'] or b-a<.5:raise ValueError('Shot is outside source or too short')
        transition=shot.get('transition','cut')
        if transition not in ['cut','dissolve']:raise ValueError('Unsupported transition')
        for black in info.get('black_intervals',[]):
            if min(b,black['out'])-max(a,black['in'])>.10:
                raise ValueError('Shot includes a detected black flash')
        total+=b-a
        if index and transition=='dissolve':total-=.18
    if not max(2,target*.65)<=total<=min(info['duration']+1,target*1.20):
        raise ValueError(f'Edit duration {total:.2f}s differs too far from target {target}s')
    for name in ['contrast','saturation']:
        value=plan.get('color',{}).get(name,1.0)
        if not isinstance(value,(int,float)) or not math.isfinite(value) or not .90<=value<=1.12:
            raise ValueError('Color adjustment exceeds allowed range')
    return round(total,3)



def exclude_black_frames(plan,info,target):
    """Subtract detected black ranges with 50 ms handles; never invent source shots."""
    import copy
    validate_plan(plan,{**info,'black_intervals':[]},target)
    result=copy.deepcopy(plan);shots=[]
    for shot in plan['segments']:
        parts=[(shot['in'],shot['out'])]
        for black in info.get('black_intervals',[]):
            left=max(0,black['in']-.05);right=min(info['duration'],black['out']+.05)
            next_parts=[]
            for a,b in parts:
                if right<=a or left>=b:next_parts.append((a,b));continue
                if left-a>=.5:next_parts.append((a,left))
                if b-right>=.5:next_parts.append((right,b))
            parts=next_parts
        for index,(a,b) in enumerate(parts):
            shots.append({**shot,'in':round(a,6),'out':round(b,6),
                          'transition':shot.get('transition','cut') if index==0 else 'cut'})
    result['segments']=shots
    validate_plan(result,info,target)
    return result


def compose(source,plan,info,target,work):
    work=Path(work);duration=validate_plan(plan,info,target)
    shots=plan['segments'];count=len(shots)
    width,height=info['width'],info['height']
    ratio=min(1,1280/max(width,height));width=int(width*ratio)//2*2;height=int(height*ratio)//2*2
    graph=[f'[0:v]split={count}'+''.join(f'[src{i}]' for i in range(count))]
    if info['has_audio']:graph.append(f'[0:a]asplit={count}'+''.join(f'[asrc{i}]' for i in range(count)))
    for i,shot in enumerate(shots):
        length=shot['out']-shot['in']
        graph.append(f'[src{i}]trim=start={shot["in"]}:end={shot["out"]},setpts=PTS-STARTPTS,'
                     f'scale={width}:{height},setsar=1,fps=30,settb=AVTB,tpad=stop_mode=clone:stop_duration=0.1,trim=duration={length}[v{i}]')
        if info['has_audio']:
            graph.append(f'[asrc{i}]atrim=start={shot["in"]}:end={shot["out"]},asetpts=PTS-STARTPTS,'
                         f'aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,'
                         f'afade=t=in:d=0.02,afade=t=out:st={max(0,length-.03)}:d=0.03[a{i}]')
    current_v='v0';current_a='a0';elapsed=shots[0]['out']-shots[0]['in']
    for i,shot in enumerate(shots[1:],1):
        next_v=f'joinedv{i}';next_a=f'joineda{i}'
        if shot.get('transition','cut')=='dissolve':
            graph.append(f'[{current_v}][v{i}]xfade=transition=fade:duration=0.18:offset={elapsed-.18}[{next_v}]')
            if info['has_audio']:graph.append(f'[{current_a}][a{i}]acrossfade=d=0.18[{next_a}]')
            elapsed-=.18
        else:
            graph.append(f'[{current_v}][v{i}]concat=n=2:v=1:a=0[{next_v}]')
            if info['has_audio']:graph.append(f'[{current_a}][a{i}]concat=n=2:v=0:a=1[{next_a}]')
        elapsed+=shot['out']-shot['in'];current_v=next_v;current_a=next_a
    contrast=plan.get('color',{}).get('contrast',1.0);saturation=plan.get('color',{}).get('saturation',1.0)
    graph.append(f'[{current_v}]eq=contrast={contrast}:saturation={saturation},fade=t=out:st={max(0,duration-.15)}:d=0.15[outv]')
    args=['-y','-i',str(source),'-filter_complex',';'.join(graph),'-map','[outv]']
    if info['has_audio']:args+=['-map',f'[{current_a}]','-c:a','aac','-b:a','160k']
    else:args+=['-an']
    partial=work/'preview.partial.mp4';final=work/'preview.mp4'
    args+=['-t',str(duration),'-c:v','libx264','-preset','fast','-crf','19','-pix_fmt','yuv420p',
           '-movflags','+faststart','-threads','2',str(partial)]
    ffmpeg(args,work/'render.log');partial.replace(final)
    ffmpeg(['-v','error','-i',str(final),'-f','null','-'],work/'decode.log')
    with VideoFileClip(str(final)) as checked:
        if abs(checked.duration-duration)>.25:raise RuntimeError('Rendered duration failed validation')
        if info['has_audio'] and checked.audio is None:raise RuntimeError('Source audio was lost')
    if digest(source)!=info['sha256']:raise RuntimeError('Source changed during processing')
    report={'duration':duration,'width':width,'height':height,'output_sha256':digest(final),
            'source_sha256':info['sha256'],'full_decode':'passed','has_audio':info['has_audio']}
    (work/'render-verification.json').write_text(json.dumps(report,indent=2))
    return final,report
