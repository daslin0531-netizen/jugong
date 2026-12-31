"""Session transport for the visible browser and the optional 4312 mirror."""
from pathlib import Path
import sys,os,json,struct,time,queue,threading,subprocess,shlex,hashlib,re,io,http.client
from PIL import Image
import pc_tools
HERE=Path(__file__).resolve().parent
PACK=HERE/'display.json'
APP=HERE/'cam_app.py'
HDR=struct.Struct('<4sIQII')
ADDRESS='192.0.2.10'
PRECHECK={
    'empty busy marker':'empty_busy',
    'CAM busy':'busy','Harness active':'harness','audio busy':'audio','pcm became busy':'audio',
    'no homepage':'homepage','unexpected homepage':'homepage','homepage changed':'homepage',
    'unexpected host':'host','Maix module unavailable':'vendor','echo cancellation':'vendor',
    'wrong foreground':'vendor','need memory':'memory','need memory after loading':'memory',
    'short input':'transfer','pack digest':'transfer'
}
def parse_ask(s):
    mt=re.fullmatch(r'JU3 ASK ([1-9][0-9]?) (arm_state|waveform_features|pitch2_source|p2_read|p2_offer) (p2|p2_v) ([0-9]|10|15|20)',s)
    if mt and pc_request_ok(mt[2],mt[3],int(mt[4])):return mt

from cam_app import request_ok as pc_request_ok

def verified_assets():
    for p,h in ((PACK,'c5724ac090c3d38d5373580a79198cdd4c84b37386f3ee39ca11d1b70af071e4'),
                (APP,'87b3b451821f693d62bc0be704a5a0fa439f9f89a87bea9624785d036a55c81e')):
        if hashlib.sha256(p.read_bytes()).hexdigest()!=h:raise ValueError('app integrity')
    if not __debug__:raise ValueError('optimized interpreter')
    return pc_tools.current_query('pitch2_source','p2',0)
def vision_status():
    c=http.client.HTTPConnection('127.0.0.1',4312,timeout=1)
    try:
        c.request('GET','/vision/status');r=c.getresponse()
        if r.status!=200:return None
        return json.loads(r.read(4096))
    except (OSError,ValueError,http.client.HTTPException):return None
    finally:c.close()
class Workbench:
    def __init__(self,log):
        self.q=queue.Queue(2);self.done=threading.Event();self.n=0
        self.log=log;self.state='等待画面'
        self.th=threading.Thread(target=self.run,daemon=True)
    def put(self,pkt):
        if not self.done.is_set():
            try:self.q.put_nowait(pkt)
            except queue.Full:pass
    def stream(self):
        while not self.done.is_set():
            try:stamp,enc,b=self.q.get(timeout=.25)
            except queue.Empty:continue
            yield HDR.pack(b'JPEG',self.n,stamp,enc,len(b))+b
            self.n+=1
        yield HDR.pack(b'DONE',self.n,0,0,0)
    def run(self):
        c=None
        try:
            st=vision_status()
            if not st or st.get('source')!='idle' or st.get('rec') or st.get('encoding'):
                self.state='仅本窗口';self.done.set();return
            while not self.done.wait(.08) and self.q.empty():pass
            if self.done.is_set():return
            from bench import idle_status
            if not idle_status(vision_status()):return
            self.state='同步中'
            c=http.client.HTTPConnection('127.0.0.1',4312,timeout=3)
            c.request('POST','/vision/input',self.stream(),{'Content-Type':'application/x-ju-jpeg'},encode_chunked=True)
            r=c.getresponse();r.read()
            self.log('WORKBENCH_EXIT',r.status,self.n)
        except (OSError,ValueError,http.client.HTTPException):self.log('WORKBENCH_UNAVAILABLE')
        finally:
            if c:c.close()
            self.state='仅本窗口';self.done.set()
    def stop(self):
        self.done.set()
        if self.th.is_alive():self.th.join(4)
        while True:
            try:self.q.get_nowait()
            except queue.Empty:break
class Session:
    def __init__(self,seconds,log,mirror=True):
        assert seconds in (95,300,900)
        self.secs=seconds;self.log=log
        self.stage='正在检查安装包';self.proc=None
        self.stop=threading.Event();self.closed=threading.Event();self.transport=threading.Event()
        self.lock=threading.Lock();self.clock=None;self.frame=self.meta=None
        self.n=self.shown=self.info=self.recv_stale=0;self.complete=False;self.restored=False;self.rc=None
        self.ready=False;self.goodbye=False;self.viewer=Workbench(log) if mirror else None
        self.first_at=self.last_at=None;self.maxgap=0;self.warn='';self.last_rendered=None;self.correction=None
        self.syncs=0;self.t0=time.monotonic();self.boardshown=False;self.terminal=False
        self.lobby=None;self.begin='';self.lobby_exit='';self.released=None;self.raw_frame=None
        self.error='';self.pushed=False;self.disarmed=False
    def cancel(self):
        self.stop.set()
    def send(self,data):
        if not self.transport.is_set() or self.closed.is_set():return False
        with self.lock:
            try:
                self.proc.stdin.write(data);self.proc.stdin.flush();return True
            except (BrokenPipeError,OSError,ValueError):return False
    def control(self,k,n):
        if k not in ('page','seen') or type(n)!=int or (k=='page' and not 0<=n<=4):return
        if not self.stop.is_set():return self.send((json.dumps({k:n})+'\n').encode('ascii'))
    def stopping(self):
        next_status=0
        while not self.closed.wait(.12):
            if self.stop.is_set():
                if self.transport.is_set():
                    self.send(b'!');self.log('CANCEL_SENT');return
            elif (self.begin and self.transport.is_set() and self.meta and not self.terminal
                  and time.monotonic()>=next_status):
                next_status=time.monotonic()+.3
                s=pc_tools.CAR.snapshot()
                fields=('seq','tick','p2_on','p2_rx','value','age_ms')
                data=[s[k] for k in fields] if s['online'] else None
                self.send((json.dumps({'p2':data},separators=(',',':'))+'\n').encode('ascii'))
            if time.monotonic()-self.t0>self.secs+245:
                self.stop.set()
                if self.proc:
                    self.log('SSH_DEADLINE')
                    self.proc.terminate()
                break
    def decode(self,stream):
        seq=-1;last=0;offset=None
        while True:
            head=stream.read(24)
            if not head:break
            kind,i,stamp,enc,n=HDR.unpack(head)
            if kind==b'DONE':
                assert n==0 and i==self.n
                self.complete=True
                break
            if (kind==b'JPEG' and 64<n<=245760) or (kind==b'META' and 2<=n<=2048):
                b=stream.read(n)
                if len(b)!=n:raise EOFError()
            else:raise ValueError('header')
            now=time.monotonic()
            if kind==b'META':
                m=json.loads(b)
                if not (isinstance(m,list) and len(m)==7 and type(m[1])==int and 0<=m[1]<5 and type(m[3])==bool
                    and m[4] in ('','data','tool','text') and type(m[5])==str and len(m[5])<=200
                    and type(m[6])==int and type(m[0]) in (int,float) and 0<=m[0]<self.secs+4):raise ValueError('meta')
                self.meta=(now,m);self.info+=1;continue
            if i<=seq or stamp<=last:raise ValueError('order')
            seq=i;last=stamp;self.n+=1
            off=now-stamp/1e6;offset=min(off,offset) if offset is not None else off
            queued=off-offset
            if queued>1.2:self.recv_stale+=1;continue
            with Image.open(io.BytesIO(b)) as im:
                if im.format!='JPEG' or im.size!=(512,384):raise ValueError('resolution')
                im.load();rgb=im.convert('RGB')
            self.raw_frame=(i,now,b,queued)
            self.frame=(i,now,rgb,queued)
            if self.last_at:self.maxgap=max(self.maxgap,now-self.last_at)
            else:self.first_at=now
            self.last_at=now
            if self.n==1 or self.n%200==0:self.log('PC_RECEIVED',self.n,seq)
            if self.viewer:self.viewer.put((stamp,enc,b))
    def consume(self):
        try:self.decode(self.proc.stdout)
        except Exception as e:
            self.warn='电脑收到的画面不完整，正在结束'
            self.log('DECODER_ERROR',type(e).__name__);self.cancel()
            try:
                while self.proc.stdout.read(65536):pass
            except Exception:pass
    def query(self,args):
        n,tool,key,win=args
        result=pc_tools.current_query(tool,key,int(win))
        self.log('SOURCE_CHECK',tool,key,result.get('source') if result.get('ok') else result.get('reason','unavailable'))
        self.send((json.dumps({'n':int(n),'result':result},separators=(',',':'))+'\n').encode('ascii'))
    def check_workbench(self):
        while not self.closed.wait(2):
            if self.viewer.done.is_set():return
            if self.viewer.n<1:continue
            st=vision_status()
            if st and st.get('source')=='cam' and st.get('fresh'):
                self.syncs+=1
                self.viewer.state='已同步'
            elif self.viewer.state=='已同步':self.viewer.state='同步中'
            if st and st.get('rec'):
                self.log('RECORDING_FLAG');self.cancel();return
    def run(self):
        try:
            defaults=verified_assets()
            gains=tuple(defaults.get(k) for k in ('kp','ki','kd'))
            self.log('DEFAULTS_VERIFIED',defaults.get('ok'),self.secs)
            if self.stop.is_set():return
            code=('SESSION_SECONDS='+str(self.secs)+'\nSOURCE_GAINS='+repr(gains)+'\n').encode('ascii')+APP.read_bytes()
            cmd=['ssh.exe','-F','NUL','-T','-o','StrictHostKeyChecking=yes','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','ConnectTimeout=6','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2','-i',str(Path.home()/'.ssh/id_jugong'),'root@'+ADDRESS]
            cmd+=['python3 -I -B -u -c '+shlex.quote("import sys;exec(compile(sys.stdin.buffer.read(%d),'ju_cam','exec'))"%len(code))]
            self.stage='正在连接松果 CAM'
            with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as proc:
                self.proc=proc
                if self.viewer:
                    self.viewer.th.start()
                    threading.Thread(target=self.check_workbench,daemon=True).start()
                watcher=threading.Thread(target=self.stopping,daemon=True);watcher.start()
                reader=threading.Thread(target=self.consume,daemon=True);reader.start()
                proc.stdin.write(code);proc.stdin.flush()
                sent=False
                try:
                    for raw in proc.stderr:
                        s=raw.decode('utf8','replace').strip()
                        if s.startswith('JU3 ASK '):
                            mt=parse_ask(s)
                            if sent and mt and not self.stop.is_set():self.query(mt.groups())
                            continue
                        if re.fullmatch(r'JU3 (READY|VENDOR_MODE|TOUCH_READY|CAPTION|VOICE_READY|EVENT|TOOL|READBACK|OFFLINE_REJECT|CAMERA_READY|AUDIO_READY|CONVERSATION_READY|STATUS|WARN|PAGE_PC|PAGE_TOUCH|EARLY_END|SUMMARY|STOP|MIRROR_END|RESTORED|FALLBACK_DISARMED|APP_EXCEPTION|XRUN|LOBBY|LOBBY_EXIT|BEGIN|RELEASED)( [a-zA-Z0-9_./,=-]+)*',s):self.log(s)
                        if s.startswith('JU3 READY ') and not sent:
                            sent=True
                            with PACK.open('rb') as f:
                                for buf in iter(lambda:f.read(131072),b''):
                                    if self.stop.is_set():proc.stdin.close();break
                                    proc.stdin.write(buf)
                                    self.stage='正在加载橘工界面    %d%%'%(100*f.tell()//PACK.stat().st_size)
                            if not proc.stdin.closed:
                                proc.stdin.flush();self.transport.set()
                                self.stage='正在打开板端启动页'
                        elif s=='JU3 TOUCH_READY':self.boardshown=True
                        elif s=='JU3 LOBBY 90':
                            self.lobby=time.monotonic();self.stage='等待在松果 CAM 上开始'
                        elif s in ('JU3 BEGIN TOUCH','JU3 BEGIN WEB'):
                            self.begin=s.split()[-1];self.stage='正在开启相机和语音'
                        elif s.startswith('JU3 LOBBY_EXIT '):
                            self.lobby_exit=s.split()[-1];self.terminal=True
                        elif s.startswith('JU3 RELEASED '):
                            self.released=(s=='JU3 RELEASED mic True spk True harness True')
                        elif s=='JU3 FALLBACK_DISARMED':self.disarmed=True
                        elif s.startswith('JU3 CONVERSATION_READY '):self.ready=True
                        elif s.startswith('JU3 WARN '):self.warn=s.split()[-1]
                        elif s.startswith('JU3 APP_EXCEPTION'):self.warn='板端会话中止，正在恢复'
                        elif s.startswith('JU3 RESTORED active '):self.restored=True
                        elif s.startswith('JU3 STOP '):self.terminal=True
                        elif s.startswith(('ssh:','Connection ','Permission denied','Host key verification failed','Warning: Identity file')):
                            self.error='ssh';self.log('SSH_CONNECTION_ERROR')
                        elif s.startswith(('NameError:','RuntimeError:','AttributeError:','SyntaxError:','ImportError:','OSError:','ValueError:','ModuleNotFoundError:','AssertionError:','TypeError:')):
                            self.error=PRECHECK.get(s.partition(':')[2].strip(),'preflight')
                            self.log('PRECHECK_ERROR',s.split(':')[0],self.error)
                finally:
                    with self.lock:
                        if not proc.stdin.closed:proc.stdin.close()
                self.rc=proc.wait(timeout=15);reader.join(4)
        except Exception as e:self.log('DESKTOP_ERROR',type(e).__name__)
        finally:
            self.terminal=True;self.transport.clear()
            if self.viewer:self.viewer.stop()
            self.frame=self.meta=self.raw_frame=None
            self.log('END',self.rc,'restored',self.restored,'ready',self.ready,'complete',self.complete,'received',self.n,'drawn',self.shown,'meta',self.info,'stale',self.recv_stale,'bench',self.syncs,'maxgap_ms',round(self.maxgap*1000),'span_s',round((self.last_at or 0)-(self.first_at or 0),3))
            self.closed.set()
