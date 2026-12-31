"""Local-only web session. No camera, audio, SSH or workbench activity at launch."""
from pathlib import Path
import sys, os, time, base64, json, io, secrets, re, threading, socket
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import Counter
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from PIL import Image
import desktop_link as link
import cam_app, bench

HOST='127.0.0.1'
PORT=4320
URL=f'http://{HOST}:{PORT}'
TWIN_CSP=("default-src 'self'; img-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; "
          "style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; "
          "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
now=time.monotonic
def valid_id(val):
    return type(val)==str and bool(re.fullmatch('[0-9a-f]{32}',val))
def dump(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def evidence(*fields):
    # Never log requests, replies, captions, images or shell output.
    print(*fields,flush=True) if sys.stdout else None

def website():
    files={}
    for p,mime in [('index.html','text/html'),('studio.css','text/css'),('studio.js','text/javascript'),('paw.svg','image/svg+xml')]:
        files['/' if p=='index.html' else '/'+p]=(mime+'; charset=utf-8',(ROOT/'web'/p).read_bytes())
    with cam_app.Art(link.PACK) as pack:
        # Procedural status waveform shared by the browser and CAM.
        for i in range(len(pack.spec['delays'][0])):
            with Image.frombytes('RGB',(335,341),pack.load('cat0_'+str(i))) as im:
                buf=io.BytesIO();im.save(buf,'PNG',compress_level=2)
                files[f'/idle/{i}.png']=('image/png',buf.getvalue())
        files['/timing.json']=('application/json',dump(pack.spec['delays'][0]))
    files['/twin/demo.html']=('text/html; charset=utf-8',(ROOT/'web'/'twin'/'demo.html').read_bytes())
    from review import make_page
    data=link.trial_snapshot(link.CUSTOM_PROFILE)
    files['/twin/review.html']=('text/html; charset=utf-8',make_page(data).encode('utf8'))
    return files

class Evidence:
    def __init__(self,folder):
        self.folder=folder
        self.lock=threading.Lock()
        self.events=Counter()
        folder.mkdir(exist_ok=False,parents=True)
    def __call__(self,*fields):
        msg=' '.join(map(str,fields))
        with self.lock:
            for tag,prefix in [('answers','JU3 CAPTION tool '),('queries','JU3 READBACK '),('touch','JU3 PAGE_TOUCH '),('pc','JU3 PAGE_PC '),('offline','JU3 OFFLINE_REJECT '),('xruns','JU3 XRUN ')]:
                if msg.startswith(prefix):self.events[tag]+=1
            try:
                with (self.folder/'counts.log').open('a',encoding='utf8') as f:f.write(f'{time.time_ns()//1000000} {msg}\n')
            except OSError:pass

class Visit:
    def __init__(self,tab,seconds,mirror,folder,factory):
        self.sid=secrets.token_hex(16);self.tab=tab
        self.log=Evidence(folder)
        self.s=factory(seconds,self.log,False)
        self.mirror=mirror;self.mirror_note='未开启';self.done=False;self.feedback=False
        self.ack=-1;self.ack_at=-1e9;self.sent={};self.last_report=-1e9
        self.visible=now();self.invisible=None;self.first=None;self.start_click=False
        self.allowed=False;self.ever=False;self.reason='';self.last_page=-1;self.prev_origin=''
        self.log('USER_OPEN_CAM',seconds,'workbench',mirror)
    def work(self):
        a=self.s
        m=None
        try:
            if self.mirror and not a.stop.is_set():
                a.stage='正在准备本机实时视觉'
                m=bench.Mirror()
                if m.prepare():
                    a.viewer=link.Workbench(self.log)
                self.mirror_note=m.note
                self.log('MIRROR_AVAILABLE',a.viewer is not None,'owned',m.owned)
            if not a.stop.is_set():a.run()
        except Exception as e:
            self.log('START_ERROR',type(e).__name__);a.error='init'
        finally:
            a.terminal=True
            if m:
                try:m.close()
                except Exception:self.log('MIRROR_CLOSE_ERROR')
            a.closed.set()
            self.done=True
            self.log('WEB_RESULT',self.ever,'rendered',a.shown,'restored',a.restored,'released',a.released)
    def cancel(self,why):
        if self.done or self.s.stop.is_set() or self.s.terminal:return
        self.reason=why;self.log('STOP_REASON',why);self.s.cancel()
    def monitor(self,t):
        if self.done:return
        if t-self.visible>2.5:self.cancel('hidden')
        elif self.first is not None and t-max(self.ack_at,self.first)>3.5:
            self.cancel('not_rendered')
    def pulse(self,t,msg):
        a=self.s
        if msg.get('visible') is not True or a.stop.is_set() or a.terminal:return
        self.visible=t
        k=msg.get('ack')
        if type(k)!=int or k<=self.ack or k not in self.sent:return
        if t-self.sent[k]>=1.3:return
        self.ack=k;self.ack_at=t;a.shown+=1
        if a.shown==1 or a.shown%200==0:self.log('WEB_DRAWN',a.shown,k)
        self.sent={i:v for i,v in self.sent.items() if i>k}
        if t-self.last_report>=.23:
            self.last_report=t;a.control('seen',k)
    def snapshot(self,t,visible=False):
        a=self.s
        d=dict(sid=self.sid,seconds=a.secs,received=a.n,shown=a.shown,
               events=dict(self.log.events),sync=a.syncs,mirrorFrames=a.viewer.n if a.viewer else 0,
               mirror=(a.viewer.state if a.viewer else self.mirror_note),source=bool(a.viewer),
               begin=a.begin,reason=self.reason,warning=a.warn,err=a.error,
               restored=a.restored,released=a.released,exit=a.lobby_exit,disarmed=a.disarmed,
               started=a.lobby is not None,ready=self.ever,feedback=self.feedback,
               completed=a.complete,rc=a.rc,maxgap=round(a.maxgap*1000))
        if self.done:
            d.update(phase='done');return d
        if a.stop.is_set() or a.terminal or a.closed.is_set():
            d.update(phase='closing');return d
        if not a.begin:
            if a.lobby is None:d.update(phase='loading',stage=a.stage)
            else:d.update(phase='lobby',secondsLeft=max(0,90-int(t-a.lobby)),touch=a.boardshown,busy=self.start_click)
            return d
        f=a.raw_frame;m=a.meta
        fresh=bool(f and 0<=t-f[1]+f[3]<1.3)
        meta=bool(m and 0<=t-m[0]<1.65)
        talking=bool(visible and fresh and meta and m[1][3] and a.ready and t-self.ack_at<1.3)
        if talking and not self.allowed:
            self.log('WEB_TALK_NOW',self.ack);self.ever=True
        self.allowed=talking
        d.update(phase='live',talk=talking,stage=a.stage,fresh=fresh,meta=meta)
        if meta:
            tm,page,state,ok,origin,reply,changes=m[1]
            if page!=self.last_page:self.log('WEB_PAGE',page);self.last_page=page
            d.update(elapsed=tm,page=page,voice=state,voiceOk=ok,origin=origin,reply=reply if visible else '',changes=changes)
        if visible and fresh and meta:d['review']=list(getattr(a,'review_steps',()))
        if visible and fresh and f[0]>self.ack:
            if self.first is None:self.first=t
            self.sent={i:v for i,v in self.sent.items() if t-v<1.3}
            self.sent[f[0]]=f[1]-f[3]
            d.update(seq=f[0],jpeg=base64.b64encode(f[2]).decode('ascii'),age=round(1000*(t-f[1]+f[3])))
        return d

class Studio:
    def __init__(self,folder=ROOT/'runs',factory=link.Session):
        self.lock=threading.Lock();self.folder=folder;self.factory=factory
        self.visit=None;self.last=now();self.quit=False;self.used=False
        self.car=link.pc_tools.CAR
        self.direct=link.pc_tools.LINK
        self.owner_seen=0
        self.gains=link.verified_assets()
    def tune_allowed(self,v):
        return (not link.analysis_only() and self.visit is v and v.tab==self.direct.owner and not v.done
            and bool(v.s.begin) and v.s.ready and v.allowed and not v.s.terminal and not v.s.stop.is_set()
            and now()-v.visible<1.3 and now()-v.ack_at<1.3)
    def handle(self,q):
        with self.lock:
            if type(q)!=dict or not valid_id(q.get('tab')):return 400,{}
            t=now();self.last=t;self.used=True
            act=q.get('act');tab=q['tab'];v=self.visit
            if self.direct.owner==tab and q.get('visible') is True:self.owner_seen=t
            if link.analysis_only() and act in ('link','offer','apply','reject'):
                return 403,dict(ok=False,reason='analysis_only')
            if act in ('link','unlink'):
                if q.get('visible') is not True or q.get('sid') or v and not v.done:return 409,{}
                if self.direct.owner not in (None,tab):return 403,{}
                if act=='link':
                    self.owner_seen=t
                    return 200,dict(ok=self.direct.open(tab))
                self.direct.close()
                return 200,dict(ok=True)
            if act=='open':
                if self.direct.owner not in (None,tab):return 409,dict(phase='occupied')
                if q.get('visible') is not True or type(q.get('seconds'))!=int or q['seconds'] not in (95,300,900) or type(q.get('mirror'))!=bool:return 400,{}
                if v and not v.done:return 409,dict(phase='occupied')
                if v and v.done and v.s.lobby is not None and not (v.s.restored and v.s.released):
                    if q.get('checked') is not True:return 409,dict(phase='check')
                self.gains=link.verified_assets()
                folder=self.folder/(time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3))
                self.visit=v=Visit(tab,q['seconds'],q['mirror'],folder,self.factory)
                self.direct.bind(lambda:self.tune_allowed(v),v.log)
                threading.Thread(target=v.work,daemon=True).start()
                return 200,dict(phase='loading',sid=v.sid,stage='正在准备松果 CAM',gains=self.gains)
            if not v or tab!=v.tab or q.get('sid')!=v.sid:
                if act!='pulse':return 403,{}
                if v and not v.done:return 200,dict(phase='occupied')
                if v and v.s.lobby is not None and not (v.s.restored and v.s.released):return 200,dict(phase='check')
                return 200,dict(phase='idle',gains=self.gains)
            a=v.s
            if act=='pulse':
                v.pulse(t,q)
                return 200,v.snapshot(t,q.get('visible') is True)
            if act in ('offer','reject','apply'):
                if q.get('visible') is not True or not self.tune_allowed(v):return 403,{}
                if act=='offer':
                    if set(q)!={'act','visible','tab','sid','kp'}:return 400,{}
                    return 200,self.direct.query('p2_offer','p2',q['kp'])
                if set(q)!={'act','visible','tab','sid','id'} or not valid_id(q.get('id')):return 400,{}
                return 200,dict(ok=self.direct.decide(q['id'],act=='apply'))
            if act in ('leave','stop'):
                v.cancel('user' if act=='stop' else 'closed')
            elif act=='begin':
                if (q.get('visible') is not True or t-v.visible>1.5 or v.done or a.stop.is_set() or
                    a.terminal or a.lobby is None or a.begin or t-a.lobby>=90 or v.start_click):return 409,{}
                v.start_click=True;v.log('BEGIN_REQUEST_WEB')
                if not a.send(b'{"begin":1}\n'):v.cancel('no_link')
            elif act=='page':
                k=q.get('page')
                if type(k)!=int or not 0<=k<5 or not a.begin or not a.meta or a.terminal or a.stop.is_set():return 400,{}
                a.control('page',k)
            elif act=='feedback' and v.done and v.ever and not v.feedback:
                fields=q.get('choices')
                if not (type(fields)==list and len(fields)==4 and all(type(i)==int and 0<=i<=4 for i in fields)):return 400,{}
                v.log('FEEDBACK',*fields);v.feedback=True
            else:return 409,{}
            return 200,dict(ok=True)
    def watchdog(self):
        with self.lock:
            t=now()
            if self.direct.owner and t-self.owner_seen>3.5:self.direct.close('页面离开，已释放连接。')
            if self.visit and self.visit.done and not getattr(self.visit,'unlinked',False):
                if self.visit.tab==self.direct.owner:self.direct.close('本次会话已结束。')
                self.visit.unlinked=True
            if self.visit and not self.visit.done:
                self.visit.monitor(t)
            elif t-self.last>(120 if self.used else 1800):self.quit=True

class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a):pass
    def setup(self):
        super().setup();self.connection.settimeout(4)
    def respond(self,status,mime='application/json',data=b'{}',extra=(),csp=None):
        self.send_response(status)
        for name,value in [('Content-Type',mime),('Content-Length',str(len(data))),('Cache-Control','no-store, private'),
            ('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),('X-Frame-Options','DENY'),
            ('Cross-Origin-Resource-Policy','same-origin'),('Permissions-Policy','camera=(), microphone=(), geolocation=()'),
            ('Content-Security-Policy',csp or "default-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")]+list(extra):
            self.send_header(name,value)
        self.end_headers();self.wfile.write(data)
    def host_ok(self):
        return (self.headers.get_all('Host')==[self.server.authority] and
                self.headers.get('Sec-Fetch-Site','none') in ('none','same-origin'))
    def do_GET(self):
        if not self.host_ok():return self.respond(403)
        if self.path=='/health':return self.respond(200,data=b'{"app":"jucam-ram-4320"}')
        route=self.path.split('?',1)[0]
        item=self.server.files.get(self.path)
        if not item:return self.respond(404)
        self.respond(200,*item,csp=TWIN_CSP if route.startswith('/twin/') else None)
    def do_POST(self):
        if (not self.host_ok() or self.path!='/api' or self.headers.get('Origin')!='http://'+self.server.authority
            or self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/json'):
            self.close_connection=True;return self.respond(403)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 1<=n<=1024:raise ValueError()
            q=json.loads(self.rfile.read(n))
            status,d=self.server.app.handle(q)
            if status==200 and q.get('act') in ('pulse','open'):
                d['analysisOnly']=link.analysis_only()
                if not d['analysisOnly']:
                    d['car']=self.server.app.car.snapshot()
                    d['tune']=self.server.app.direct.state(q['tab'])
            body=dump(d)
        except (ValueError,TypeError,RecursionError):
            self.close_connection=True;return self.respond(400)
        except Exception as e:
            evidence('LOCAL_ERROR',type(e).__name__);return self.respond(500)
        self.respond(status,data=body)

class Local(ThreadingHTTPServer):
    allow_reuse_address=False
    def server_bind(self):
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()
    def handle_error(self,*x):pass

def service(app,port=PORT):
    files=website()
    server=Local((HOST,port),Handler)
    server.authority=HOST+':'+str(server.server_port);server.files=files;server.app=app
    return server

def serve(server):
    def monitor_car():
        app=server.app
        last=None
        while not app.quit:
            if not link.analysis_only() and app.used and now()-app.last<4:
                app.car.poll()
                s=app.car.snapshot()
                v=app.visit
                if v and not v.done and last!=(v.sid,s['reason']):
                    v.log('P2_STATUS',s['reason'])
                    last=(v.sid,s['reason'])
            time.sleep(.24)
    threading.Thread(target=monitor_car,daemon=True).start()
    threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.2},daemon=True).start()
    try:
        while not server.app.quit:
            server.app.watchdog()
            time.sleep(.12)
    finally:
        server.app.direct.close()
        server.shutdown();server.server_close()
