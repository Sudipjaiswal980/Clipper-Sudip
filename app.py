import os, uuid, subprocess, json, threading, time
from pathlib import Path
from flask import Flask, request, jsonify, render_template, send_from_directory
from werkzeug.utils import secure_filename
app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH']=250*1024*1024
ROOT=Path(os.environ.get('DATA_DIR','/tmp/clipforge')); ROOT.mkdir(parents=True,exist_ok=True)
jobs={}; lock=threading.Lock(); worker=threading.Lock()
def run(cmd):
    return subprocess.run(cmd,check=True,capture_output=True,text=True,timeout=1800).stdout
def status(j,**kw):
    with lock: jobs[j].update(kw)
def process(j, folder, source, count, length):
    try:
      with worker:
        status(j,state='processing',message='Preparing video')
        if source.startswith('https://'):
          run(['yt-dlp','--no-playlist','--max-filesize','250M','--merge-output-format','mp4','-f','bv*[height<=720]+ba/b[height<=720]','-o',str(folder/'source.%(ext)s'),source])
          files=[f for f in folder.glob('source.*') if f.suffix not in ('.part','.ytdl')]
          if not files: raise ValueError('Download failed or video too large')
          src=files[0]
        else: src=Path(source)
        info=json.loads(run(['ffprobe','-v','quiet','-show_format','-of','json',str(src)]))
        duration=float(info['format']['duration'])
        if duration<2 or duration>3600: raise ValueError('Video must be 2 seconds to 60 minutes')
        status(j,message='Transcribing audio')
        from faster_whisper import WhisperModel
        model=WhisperModel('tiny',device='cpu',compute_type='int8')
        segments,_=model.transcribe(str(src),vad_filter=True)
        segments=[(s.start,s.end,s.text.strip()) for s in segments]
        # Evenly spaced candidate clips; not semantic highlight detection.
        n=min(count,max(1,int(duration//length)))
        span=min(length,duration)
        results=[]
        for i in range(n):
          start=0 if n==1 else (duration-span)*i/(n-1)
          status(j,message=f'Rendering clip {i+1}/{n}')
          def stamp(t):
            ms=max(0,int(round(t*1000))); return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'
          srt=folder/'captions.srt'
          lines=[]
          for a,b,t in segments:
            a=max(a,start)-start; b=min(b,start+span)-start
            if b>a and t: lines.append(f'{len(lines)+1}\\n{stamp(a)} --> {stamp(b)}\\n{t}\\n')
          srt.write_text('\\n'.join(lines),encoding='utf-8')
          out=folder/f'clip-{i+1}.mp4'
          vf='scale=360:640:force_original_aspect_ratio=increase,crop=360:640,setsar=1'
          if lines: vf+=f",subtitles={srt}:force_style='Fontsize=22,Outline=2,Alignment=2,MarginV=28'"
          run(['ffmpeg','-y','-ss',str(start),'-i',str(src),'-t',str(span),'-vf',vf,'-c:v','libx264','-preset','ultrafast','-crf','25','-c:a','aac','-movflags','+faststart',str(out)])
          results.append(out.name)
          status(j,clips=results.copy())
        status(j,state='done',message='Finished')
    except Exception as e: status(j,state='error',message=str(e)[:500])
@app.get('/')
def home(): return render_template('index.html')
@app.post('/api/jobs')
def create():
    f=request.files.get('video'); url=request.form.get('url','').strip()
    if not f and not url: return jsonify(error='Upload a video or enter a YouTube URL'),400
    if url and not (url.startswith('https://www.youtube.com/watch?v=') or url.startswith('https://youtu.be/')): return jsonify(error='Use a YouTube watch or youtu.be link'),400
    try: count=int(request.form.get('count',5)); length=int(request.form.get('length',30))
    except ValueError: return jsonify(error='Invalid settings'),400
    if count not in (5,10) or length not in (15,30,60): return jsonify(error='Invalid settings'),400
    j=uuid.uuid4().hex; folder=ROOT/j; folder.mkdir()
    if f:
      name=secure_filename(f.filename or '') or 'video.mp4'; src=folder/('upload-'+name); f.save(src); source=str(src)
    else: source=url
    with lock: jobs[j]={'state':'queued','message':'Waiting','clips':[]}
    threading.Thread(target=process,args=(j,folder,source,count,length),daemon=True).start()
    return jsonify(id=j)
@app.get('/api/jobs/<j>')
def job(j):
    with lock: data=jobs.get(j)
    return jsonify(data or {'state':'error','message':'Job not found; server may have restarted'}),200 if data else 404
@app.get('/files/<j>/<name>')
def files(j,name):
    if j not in jobs or name not in jobs[j]['clips']: return 'Not found',404
    return send_from_directory(ROOT/j,name,as_attachment=request.args.get('download')=='1')
@app.errorhandler(413)
def too_large(e): return jsonify(error='Maximum upload size is 250 MB'),413
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT',5000)))
