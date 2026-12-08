"""Password-protected, single-user subtitle studio for a persistent server."""
from __future__ import annotations
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import base64, copy, hashlib, hmac, json, math, os, re, secrets, shutil, subprocess, threading, time, uuid
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from caption_core import defaults, upgrade_style, group_words, validate_project, render_overlay, layout_schedule, srt, export_video

STORAGE = Path(os.environ.get('CAPTION_DATA_DIR', str(ROOT / 'data'))).resolve()
STORAGE.mkdir(parents=True, exist_ok=True)
DATA = STORAGE / 'projects'; DATA.mkdir(exist_ok=True)
CACHE = STORAGE / 'cache'; CACHE.mkdir(exist_ok=True)
MODELS = STORAGE / 'models'; MODELS.mkdir(exist_ok=True)
FFMPEG = os.environ.get('CAPTION_FFMPEG', 'ffmpeg')
FFPROBE = os.environ.get('CAPTION_FFPROBE', 'ffprobe')
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY','1')
os.environ.setdefault('HF_HUB_DISABLE_SYMLINKS_WARNING','1')
app = FastAPI(title='Caption Studio', docs_url=None, redoc_url=None, openapi_url=None)
jobs = {}; pool = ThreadPoolExecutor(max_workers=1); models = {}; lock = threading.RLock()

def access_password():
    password = os.environ.get('CAPTION_PASSWORD', '')
    if not password:
        path = STORAGE / '.access-password'
        if not path.exists():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    output.write(secrets.token_urlsafe(24) + '\n')
            except FileExistsError:
                pass
        password = path.read_text('utf-8').strip()
    if len(password) < 12:
        raise RuntimeError('CAPTION_PASSWORD must contain at least 12 characters')
    return password

ACCESS_DIGEST = hashlib.sha256(('admin:' + access_password()).encode()).digest()
ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get('CAPTION_ALLOWED_HOSTS', '*').split(',')}

@app.middleware('http')
async def private_server(request: Request, call_next):
    authority = request.headers.get('host', '')
    host = urlsplit('//'+authority).hostname or ''
    if '*' not in ALLOWED_HOSTS and host.lower() not in ALLOWED_HOSTS:
        return JSONResponse({'detail':'Unknown host'},403)
    origin = request.headers.get('origin')
    if origin and origin not in {f'http://{authority}', f'https://{authority}'}:
        return JSONResponse({'detail':'Cross-origin requests rejected'},403)
    if request.url.path != '/api/health':
        credentials = b''
        header = request.headers.get('authorization', '')
        if header.lower().startswith('basic '):
            try:
                credentials = base64.b64decode(header[6:], validate=True)
            except (ValueError, TypeError):
                pass
        if not hmac.compare_digest(hashlib.sha256(credentials).digest(), ACCESS_DIGEST):
            return Response('Sign in to Caption Studio', 401,
                            headers={'WWW-Authenticate':'Basic realm="Caption Studio", charset="UTF-8"',
                                     'Cache-Control':'no-store'})
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    if not request.url.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'no-store'
    return response

@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({'detail':str(exc)},422)

def directory(pid):
    if not re.fullmatch(r'[a-f0-9]{32}',pid): raise HTTPException(404,'Unknown project')
    path=DATA/pid
    if not path.is_dir(): raise HTTPException(404,'Project not found')
    return path

def read_project(pid):
    return upgrade_style(json.loads((directory(pid)/'project.json').read_text('utf-8')))

def write_project(p):
    validate_project(p)
    dest=directory(p['id'])/'project.json'
    temp=dest.with_suffix('.tmp')
    with lock:
        temp.write_text(json.dumps(p,ensure_ascii=False,indent=2,allow_nan=False),'utf-8')
        os.replace(temp,dest)
    return p

def clean_project(pid,p):
    old=read_project(pid)
    p=copy.deepcopy(p)
    p['id']=pid; p['version']=1; p['media']=old['media']; p['source_words']=old['source_words']
    p['name']=str(p.get('name',old['name']))[:200]
    validate_project(p)
    return p

def run(args):
    result=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=0x08000000 if os.name=='nt' else 0)
    if result.returncode: raise ValueError(result.stderr.decode('utf-8',errors='replace')[-2500:])
    return result.stdout

def probe(path):
    j=json.loads(run([FFPROBE,'-v','error','-show_streams','-show_format','-of','json',str(path)]))
    vs=next((s for s in j['streams'] if s['codec_type']=='video'),None)
    if not vs: raise ValueError('В файле нет видеодорожки')
    duration=float(j.get('format',{}).get('duration',vs.get('duration',0)))
    if not math.isfinite(duration) or duration<=0: raise ValueError('Не удалось определить длительность')
    a,b=vs.get('avg_frame_rate','30/1').split('/')
    return {'width':int(vs['width']),'height':int(vs['height']),'duration':duration,'fps':float(a)/float(b) if float(b) else 30,'has_audio':any(s['codec_type']=='audio' for s in j['streams'])}

def launch(fn):
    jid=uuid.uuid4().hex
    jobs[jid]={'state':'running','progress':0,'message':'В очереди'}
    def execute():
        try:
            result=fn(jobs[jid]) or {}
            jobs[jid].update(result,state='done',progress=1,message='Готово')
        except Exception as exc:
            jobs[jid].update(state='error',message=str(exc))
    pool.submit(execute)
    return {'job_id':jid}

@app.get('/api/health')
def health():
    return {'ok':True,'ffmpeg':bool(shutil.which(FFMPEG)), 'ffprobe':bool(shutil.which(FFPROBE)), 'local':False}

@app.get('/api/projects')
def list_projects():
    result=[]
    for path in sorted(DATA.glob('*/project.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            p=json.loads(path.read_text('utf-8'));result.append({'id':p['id'],'name':p['name']})
        except (ValueError,KeyError): pass
    return result

@app.post('/api/upload')
def upload(file: UploadFile=File(...)):
    if Path(file.filename or '').suffix.lower() not in {'.mp4','.mov'}: raise ValueError('Выберите MP4 или MOV')
    pid=uuid.uuid4().hex; path=DATA/pid;path.mkdir()
    original=path/('original'+Path(file.filename).suffix.lower())
    with original.open('wb') as f: shutil.copyfileobj(file.file,f)
    meta=probe(original)
    # Normalize rotation/SAR and codec for reliable browser playback and matching export.
    playable=path/'video.mp4'
    run([FFMPEG,'-y','-v','error','-i',str(original),'-map','0:v:0','-map','0:a:0?',
         '-vf','scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1',
         '-c:v','libx264','-preset','veryfast','-crf','18','-pix_fmt','yuv420p',
         '-c:a','aac','-b:a','192k','-movflags','+faststart',str(playable)])
    meta=probe(playable);meta['url']=f'/api/projects/{pid}/media';meta['original_name']=file.filename
    p={'version':1,'id':pid,'name':Path(file.filename).stem,'media':meta,'source_words':[],'phrases':[],**defaults()}
    return write_project(p)

@app.get('/api/projects/{pid}')
def get_project(pid): return read_project(pid)

@app.put('/api/projects/{pid}')
def save_project(pid,p:dict): return write_project(clean_project(pid,p))

@app.get('/api/projects/{pid}/media')
def media(pid): return FileResponse(directory(pid)/'video.mp4',media_type='video/mp4')

@app.post('/api/projects/{pid}/transcribe')
def transcribe(pid,options:dict):
    p=read_project(pid)
    if not p['media'].get('has_audio'): raise ValueError('В видео нет звука. Можно добавить фразы вручную.')
    modelname=options.get('model','base');language=options.get('language','ru')
    if modelname not in {'tiny','base','small','medium'}: raise ValueError('Неизвестная модель')
    if language not in {'ru','uk','en','auto'}: raise ValueError('Язык: ru, uk, en или auto')
    def work(job):
        from faster_whisper import WhisperModel
        job.update(message='Извлечение аудио',progress=.03)
        wav=directory(pid)/'audio.wav'
        run([FFMPEG,'-v','error','-y','-i',str(directory(pid)/'video.mp4'),'-vn','-ac','1','-ar','16000',str(wav)])
        job.update(message='Подготовка модели на сервере; первая загрузка требует интернета',progress=.06)
        if modelname not in models:
            snapshots=list((MODELS/f'models--Systran--faster-whisper-{modelname}'/'snapshots').glob('*'))
            cached=next((s for s in snapshots if (s/'model.bin').exists() and (s/'tokenizer.json').exists()),None)
            models[modelname]=WhisperModel(str(cached) if cached else modelname,device='cpu',compute_type='int8',cpu_threads=max(1,min(8,os.cpu_count() or 4)),download_root=str(MODELS))
        job.update(message='Распознавание речи на сервере',progress=.1)
        segments,info=models[modelname].transcribe(str(wav),language=None if language=='auto' else language,word_timestamps=True,vad_filter=True,vad_parameters={'min_silence_duration_ms':400},beam_size=5,condition_on_previous_text=False)
        words=[]
        for segment in segments:
            for w in segment.words or []:
                text=w.word.strip();start=max(0.,float(w.start));end=min(p['media']['duration'],float(w.end))
                if not text or end<=start: continue
                # Whisper's word unit is retained; refuse an ambiguous multiword unit rather than fabricate timings.
                if len(text.split())!=1: raise ValueError('Движок вернул несколько слов с одним таймингом. Требуется ручная проверка: '+text)
                if words and start < words[-1]['end']:
                    # Small rounding overlap is resolved explicitly, never by equal duration allocation.
                    start=words[-1]['end']
                    if end<=start: continue
                words.append({'id':uuid.uuid4().hex,'text':text,'start':start,'end':end,'probability':float(w.probability),'timing_source':'asr'})
            job.update(progress=min(.95,.1+.85*segment.end/p['media']['duration']),message=f'Распознано {segment.end:.1f} с')
        p['source_words']=copy.deepcopy(words)
        p['phrases']=group_words(words,p['media'],p['style'],p['rules'])
        p['recognition']={'engine':'faster-whisper','model':modelname,'language':info.language,'word_timing':'model word alignment; estimates, not ground truth'}
        write_project(p)
        return {'project':p,'word_count':len(words)}
    return launch(work)

@app.get('/api/jobs/{jid}')
def job(jid):
    if jid not in jobs: raise HTTPException(404,'Job not found (server may have restarted)')
    return copy.deepcopy(jobs[jid])

@app.post('/api/projects/{pid}/group')
def regroup(pid,p:dict):
    p=clean_project(pid,p)
    words=[copy.deepcopy(w) for ph in p['phrases'] for w in ph['words']] or copy.deepcopy(p['source_words'])
    p['phrases']=group_words(words,p['media'],p['style'],p['rules'])
    return p

@app.post('/api/projects/{pid}/layout')
def layout(pid,p:dict):
    p=clean_project(pid,p)
    digest=hashlib.sha256(json.dumps(p,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    out=CACHE/digest;out.mkdir(exist_ok=True)
    states=layout_schedule(p);result=[]
    for i,state in enumerate(states):
        dest=out/f'{i}.png'
        if not dest.exists(): render_overlay(p,(state['start']+state['end'])/2).save(dest)
        result.append({'start':state['start'],'end':state['end'],'url':f'/cache/{digest}/{i}.png'})
    return {'states':result,'warnings':[]}

@app.post('/api/projects/{pid}/export')
def export(pid,p:dict):
    p=write_project(clean_project(pid,p));snapshot=copy.deepcopy(p)
    def work(job):
        job.update(message='Экспорт MP4 на сервере')
        out=directory(pid)/('export-'+uuid.uuid4().hex[:8]+'.mp4')
        export_video(snapshot,directory(pid)/'video.mp4',out,ffmpeg=FFMPEG,progress=lambda v:job.update(progress=v))
        return {'url':f'/api/projects/{pid}/exports/{out.name}'}
    return launch(work)

@app.get('/api/projects/{pid}/exports/{name}')
def exported(pid,name):
    if not re.fullmatch(r'export-[a-f0-9]{8}\.mp4',name): raise HTTPException(404)
    return FileResponse(directory(pid)/name,media_type='video/mp4',filename='captioned.mp4')

@app.get('/api/projects/{pid}/srt')
def download_srt(pid): return Response(srt(read_project(pid)),media_type='application/x-subrip',headers={'Content-Disposition':'attachment; filename="subtitles.srt"'})

@app.get('/api/projects/{pid}/json')
def download_json(pid): return FileResponse(directory(pid)/'project.json',media_type='application/json',filename='project.json')

@app.post('/api/projects/{pid}/import')
def import_json(pid,p:dict):
    """Restore editable data from a JSON file while binding to an uploaded local video."""
    old=read_project(pid)
    if abs(p['media']['duration']-old['media']['duration'])>.1: raise ValueError('Длительность видео не совпадает с проектом')
    p['id']=pid;p['media']=old['media'];upgrade_style(p);validate_project(p)
    return write_project(p)

app.mount('/cache',StaticFiles(directory=CACHE),name='cache')
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='assets')
app.mount('/',StaticFiles(directory=ROOT/'static',html=True),name='static')

if __name__=='__main__':
    import uvicorn
    port = int(os.environ.get('SERVER_PORT', os.environ.get('PORT', '8765')))
    uvicorn.run(app,host=os.environ.get('CAPTION_BIND','0.0.0.0'),port=port,proxy_headers=False)
