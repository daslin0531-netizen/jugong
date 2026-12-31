"""One operator-owned connection. Only P2Q and a single explicitly confirmed P2K can leave it."""
import re, socket, secrets, time, threading, collections, math
from telemetry import Telemetry, FIELDS, _row_valid
HOST=('192.0.2.20',1234)
FRAME=re.compile(rb'seq:(\d{1,10}),tick:(\d{1,10}),p2_on:([01]),p2_rx:(\d{1,10}),p2_v:(-?\d{1,5})')
KPS=(5,9,10,15,20)
ACK=re.compile(rb'P2R,([0-9A-F]{8}),([0-9A-F]{8}),(\d{1,5}),(0|5|9|10|15|20),16,0,1,(READY|WAIT|LOCK|DENY|OK)')
now=time.monotonic
def crc(b):
    c=0
    for n in b:
        c^=n
        for _ in range(8):c=((c<<1)^(7 if c&128 else 0))&255
    return ('%02X'%c).encode()
def frame(data):
    s=data.encode('ascii')
    return b'!'+s+b'*'+crc(s)+b'\n'
def reply(line):
    if len(line)<4 or not line.startswith(b'#') or line[-3:-2]!=b'*':return
    payload=line[1:-3]
    if crc(payload)!=line[-2:]:return
    m=ACK.fullmatch(payload)
    if not m:return
    req,t,v,k,mode=(x.decode('ascii') for x in m.groups())
    if int(v)>65535 or (mode=='READY')!=(t!='00000000') or (mode in ('READY','LOCK','OK')) and not int(k):return
    if mode=='WAIT' and int(k):return
    return req,t,int(v),int(k),mode

class Direct:
    def __init__(self):
        self.guard=threading.RLock()
        self.gen=0;self.running=self.connected=False
        self.sock=None;self.owner=None;self.authorized=None;self.log=lambda *a:None
        self._clear('')
        self.car=Telemetry(fetch=self.stream)
    def _clear(self,msg):
        self.start=now();self.rows=collections.deque(maxlen=600);self.total=0
        self.stamp=0;self.last_data=0;self.last_ok=0;self.streak=0
        self.current=self.pending=self.job=self.req=None
        self.next_query=0;self.status=msg;self.hold=0
    def stream(self):
        with self.guard:
            m=dict(is_conn=self.connected,rx_hz=int(now()-self.last_data<.65),
                ch_names=FIELDS,updated_at=self.stamp,total_buffered_pts=self.total,
                total_t_max=self.rows[-1][0] if self.rows else 0)
            return dict(meta=m,samples=list(self.rows),window_pts=len(self.rows))
    def _note(self,msg,duration=4):
        self.status=msg;self.hold=now()+duration
    def _lose(self,why):
        if self.job:
            why='写入结果未确认，请核对 RAM。' if self.job['sent'] else '条件变化，已取消写入。'
            self.log('P2_VERIFY_FAILED' if self.job['sent'] else 'P2_ABORT')
        self.pending=self.job=self.current=None
        self._note(why)
    def open(self,tab):
        with self.guard:
            if self.running:return self.owner==tab
            self.gen+=1;gen=self.gen
            self._clear('正在连接无线调试器…')
            self.owner=tab;self.running=True
            threading.Thread(target=self._loop,args=(gen,),daemon=True).start()
            return True
    def close(self,why='已断开实车。'):
        with self.guard:
            self.gen+=1
            self._lose(why)
            self.running=self.connected=False;self.req=None;self.owner=None;self.rows.clear()
            s=self.sock;self.sock=None
            if s:
                try:s.shutdown(socket.SHUT_RDWR)
                except OSError:pass
        self.car.poll()
    def bind(self,allowed,log):
        with self.guard:
            if self.job:self._lose('会话已切换。')
            self.req=None;self.next_query=0
            self.authorized=allowed;self.log=log
            self.pending=None
    def _allowed(self):return self.authorized is not None and self.authorized()
    def _mode(self):
        if not self.connected:return 'offline'
        if not self.current or now()-self.current[0]>=1.5 or now()-self.last_data>=.65:return 'stale'
        if self.current[3]!='READY' or self.streak<2:return 'locked'
        return 'ok'
    def _expire(self):
        if self.pending:
            o=self.pending
            if (not self._allowed() or now()>=o['deadline'] or self._mode()!='ok'
                    or self.current[1:3]!=(o['version'],o['from'])):
                self.pending=None;self._note('提案过期或条件变化，请重新提议。')
                self.log('P2_EXPIRED')
    def state(self,tab):
        with self.guard:
            self._expire()
            if self.owner and self.owner!=tab:return dict(connected=False,ready=False,event='实车正在另一个窗口使用。',reason='offline')
            mode=self._mode()
            c=self.current if mode in ('ok','locked') and self.current[3]!='WAIT' else None
            ready=mode=='ok' and not self.job
            p=None
            if self.pending and ready:
                p={k:self.pending[k] for k in ('id','kp','version')}
                p['remaining']=max(0,math.ceil(self.pending['deadline']-now()))
            note=self.status
            if self.connected and now()>self.hold:
                note={'ok':'','locked':'板端锁定，请检查遥控关闭及 3508 静止反馈。','stale':'等待新版固件回读和连续反馈。'}[mode]
                if self.current and self.current[3]=='WAIT':note='控制板已响应，等待 3508 首帧初始化。'
            if self.job:note='正在等待独立回读，请勿重复操作。'
            return dict(connected=self.running,ready=ready,reason=mode,kp=c[2] if c else None,
                version=c[1] if c else None,age_ms=int((now()-c[0])*1000) if c else None,
                proposal=p,event=note,zero=bool(c))
    def query(self,tool,key,win):
        # The voice channel is confined to inspection and proposal creation.
        with self.guard:
            self._expire()
            fail=lambda why:dict(ok=False,reason=why)
            if (key!='p2' or type(win)!=int or not
                ((tool=='p2_read' and win==0) or (tool=='p2_offer' and win in KPS))):return fail('invalid')
            if not self._allowed():return fail('offline')
            if self.job:return fail('busy')
            mode=self._mode()
            if mode not in ('ok','locked'):return fail(mode)
            stamp,v,k,status=self.current
            if not k:return fail('locked')
            if tool=='p2_offer':
                if mode!='ok':return fail(mode)
                if win==k:return fail('same')
                if self.pending:return fail('pending')
                self.pending=dict(id=secrets.token_hex(16),kp=win,version=v,deadline=now()+30,created=now(),**{'from':k})
                self.log('P2_OFFER',k,win,v)
                self._note('等待网页确认。')
            self.log('P2_RAM_READ',k,v)
            return dict(ok=True,tool=tool,channel='p2',source='mcu_p2_ram',kp=k,
                        ki_milli=16,kd=0,zero=True,version=v,age_ms=int((now()-stamp)*1000),
                        proposal=self.pending['kp'] if self.pending else None)
    def decide(self,token,apply):
        with self.guard:
            self._expire();p=self.pending
            if not p or type(token)!=str or token!=p['id'] or now()-p['created']<.5 or type(apply)!=bool:return False
            self.pending=None
            if not apply:
                self._note('已取消，未写入。');self.log('P2_REJECT');return True
            # Force a brand new request bound to the confirmation, not a cached ticket.
            self.req=None;self.next_query=0
            self.job=dict(p,stage='before',sent=False,by=min(p['deadline'],now()+1.4))
            self.log('P2_CONFIRMED',p['from'],p['kp'],p['version'])
            return True
    def _invalid(self):
        self.streak=0;self.rows.clear();self.stamp=0;self.last_data=0
        self.req=None
        self._lose('收到异常数据，需重新核对反馈。')
    def _diag(self,m):
        t=now();row=[t-self.start,*map(int,m.groups())]
        if not _row_valid(row):return self._invalid()
        prev=self.rows[-1] if self.rows else None
        ok=row[3]==1 and ((row[2]-row[4])&0xffffffff)<100 and row[5]==0
        if prev and not (((row[1]-prev[1])&0xffffffff)==1 and
             1<=((row[2]-prev[2])&0xffffffff)<=60 and 1<=((row[4]-prev[4])&0xffffffff)<=159 and t-self.last_data<.65):
            ok=False
        if not ok and (self.pending or self.job):self._lose('反馈变化，已取消提案。')
        self.streak=self.streak+1 if ok else 0
        self.last_data=t;self.rows.append(row);self.total+=1
        self.stamp=time.time_ns()//1_000_000
    def _request(self,s,stage,ticket=None,kp=None):
        n=secrets.token_hex(4).upper()
        payload='P2Q,'+n
        if stage=='write':
            assert self.job and self.job['stage']=='before' and not self.job['sent'] and kp in KPS
            assert ticket and ticket!='00000000' and re.fullmatch('[0-9A-F]{8}',ticket)
            payload='P2K,%s,%s,%02d'%(n,ticket,kp)
            self.job.update(stage='write',sent=True);self.current=None
        self.req=(stage,n,now());s.sendall(frame(payload))
    def _receive(self,s,line):
        m=FRAME.fullmatch(line)
        if m:self._diag(m);return
        if line.startswith(b'seq:') or b'p2_rx:' in line:return self._invalid()
        r=reply(line)
        if not r or not self.req or r[0]!=self.req[1]:return
        stage,_,start=self.req
        if now()-start>=1.1:return
        _,ticket,v,k,status=r
        self.req=None;self.next_query=now()+.48
        if stage=='write':
            if not self.job:return
            if status!='OK' or k!=self.job['kp'] or v!=((self.job['version']+1)&65535):
                if status=='DENY':
                    self.job=None;self._note('控制板拒绝写入，请核对停机状态。');self.log('P2_DENIED')
                else:self._lose('回执不匹配。')
                self.next_query=0;return
            self.log('P2_ACK',k,v)
            self.job['stage']='after'
            self._request(s,'after');return
        if status not in ('READY','LOCK','WAIT'):return self._lose('回读格式不符。')
        self.current=(start,v,k,status)
        if stage=='after':
            if not self.job:return
            if status!='WAIT' and k==self.job['kp'] and v==((self.job['version']+1)&65535):
                self.log('P2_VERIFIED',self.job['from'],k,v)
                self._note('独立回读成功，Kp %d → %d，版本 %d。'%(self.job['from'],k,v),10)
                self.job=None
            else:self._lose('独立回读未通过。')
        elif stage=='before':
            o=self.job
            if not o:return
            if (self._mode()!='ok' or not self._allowed() or now()>=o['by'] or v!=o['version'] or k!=o['from']):
                return self._lose('写前条件已改变。')
            self._request(s,'write',ticket,o['kp'])
        self._expire()
    def _advance(self,s):
        self._expire()
        t=now()
        if self.req and t-self.req[2]>=1.1:
            self.req=None;self._lose('未收到参数回读，请核对固件版本。')
            self.next_query=t+.25
        if self.job and not self.job['sent'] and (not self._allowed() or t>=self.job['by'] or self._mode()!='ok'):
            self.req=None;self._lose('写前条件已改变。')
        if self.total>=8 and t-self.last_data<.65 and not self.req and t>=self.next_query:
            self._request(s,'before' if self.job and self.job['stage']=='before' else 'monitor')
        if t-(self.last_data or self.start)>4:raise TimeoutError()
    def _loop(self,gen):
        why='无线连接已断开，请核对网络及调试器。'
        try:
            with socket.create_connection(HOST,timeout=4) as s:
                s.settimeout(.08)
                with self.guard:
                    if gen!=self.gen:return
                    self.sock=s;self.connected=True;self.start=now()
                buf=b''
                while True:
                    try:
                        b=s.recv(4096)
                        if not b:break
                    except socket.timeout:b=b''
                    parts=(buf+b).split(b'\n');buf=parts.pop()
                    if len(buf)>1024:raise ValueError()
                    with self.guard:
                        if gen!=self.gen:break
                        for line in parts:
                            self._receive(s,line.rstrip(b'\r'))
                        self._advance(s)
        except (OSError,ValueError):pass
        finally:
            dropped=False
            with self.guard:
                if gen==self.gen:
                    self._lose(why)
                    self.sock=self.owner=self.req=None;self.running=self.connected=False;self.rows.clear()
                    dropped=True
            if dropped:self.car.poll()
