"""The model can observe and propose. Only Studio accepts a local approval."""
from pathlib import Path
import hashlib,re,math
from ram import Direct
LINK=Direct()
CAR=LINK.car
PROJECT=Path(__file__).resolve().parent.parent/'local'/'rtt_arm_test'
def source_defaults():
    p=PROJECT/'user/thread/Src/logic_thread.cpp'
    src=p.read_bytes()
    assert hashlib.sha256(src).hexdigest()=='34bbb53518dacbc4b169fb012aa89e2e0d029db948eee0bc1e89c4fd03fe2de2'
    s=src.decode('gbk')
    section=s[s.index('static void pitch2_prepare('):s.index('static int16_t pitch2_servo(')]
    match=re.search(r'fp32\s+param\[5\]\s*=\s*\{([^}]+)\};\s*pid_init\(&p2_pid,\s*PID_POSITION,\s*param\);',section)
    assert match
    values=[float(v.strip().rstrip('f')) for v in match[1].split(',')]
    assert len(values)==5 and all(math.isfinite(v) for v in values)
    alg=(PROJECT/'user/lib/Src/pid.c').read_bytes()
    assert hashlib.sha256(alg).hexdigest()=='ff91ca5a129977f3f07d6ffa7d12fcc1594ef2850125d60ce04e71c2c15e06be'
    for i,k in enumerate(['Kp','Ki','Kd','max_out','max_iout']):
        assert re.search((r'pid->'+k+r'\s*=\s*PID\['+str(i)+r'\];').encode(),alg)
    return dict(ok=True,tool='pitch2_source',channel='p2',kp=values[0],ki=values[1],kd=values[2],source='code_defaults_only')
def current_query(tool,key,win):
    if tool in ('p2_offer','p2_read'):return LINK.query(tool,key,win)
    if (tool,key,win)==('pitch2_source','p2',0):
        try:return source_defaults()
        except Exception:return dict(ok=False,reason='unavailable')
    return CAR.query(tool,key,win)
