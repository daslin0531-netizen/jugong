"""One Maix capture. Frame format matches the installed feeder_camera.py.
The preview never owns another camera. Its bounded queue cannot hold up stdout.
"""
import os,sys,time,struct,socket,threading,queue,io

PREVIEW=struct.Struct('<4sIQII')
def write_all(fd,b):
    v=memoryview(b)
    while v:
        n=os.write(fd,v)
        if n<=0:raise BrokenPipeError()
        v=v[n:]

def preview_loop(feed,stop,path):
    from PIL import Image
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as dest:
        dest.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,512*1024)
        dest.setblocking(False)
        while not stop.is_set():
            try:n,us,buf=feed.get(timeout=.25)
            except queue.Empty:continue
            try:
                if time.monotonic_ns()//1000-us>400000:continue
                a=time.monotonic_ns()//1000
                out=io.BytesIO()
                with Image.frombytes('RGB',(512,384),buf) as im:im.save(out,format='JPEG',quality=78,subsampling=2)
                b=out.getvalue()
                if len(b)>180000:continue
                dest.sendto(PREVIEW.pack(b'JPEG',n,us,max(0,time.monotonic_ns()//1000-a),len(b))+b,path)
            except (BlockingIOError,OSError,ValueError):continue

def fanout(cam,fd,path,limit=None):
    q=queue.Queue(1);stop=threading.Event()
    worker=threading.Thread(target=preview_loop,args=(q,stop,path),daemon=True);worker.start()
    nxt=0;seq=0
    try:
        while limit is None or seq<limit:
            img=cam.read(block=False)
            if img is None:
                time.sleep(.005);continue
            us=time.monotonic_ns()//1000
            buf=bytes(img.to_bytes())
            if len(buf)!=512*384*3:raise ValueError('unexpected capture dimension')
            write_all(fd,struct.pack('<I',len(buf)))
            write_all(fd,buf)
            if us>=nxt and not q.full():
                q.put_nowait((seq,us,buf));nxt=us+90000
            seq+=1
    finally:
        stop.set();worker.join(.45)

def main():
    fd=os.dup(1)
    with open(os.devnull,'wb') as null:os.dup2(null.fileno(),1)
    from maix import camera,image
    from maix._maix.camera import AeMode
    opts=sys.argv[1:]
    if len(opts)>=2 and opts[0].isdigit() and tuple(map(int,opts[:2]))!=(512,384):
        raise ValueError('camera size')
    fps=int(opts[opts.index('--fps')+1]) if '--fps' in opts else 15
    pipe=os.path.join(os.path.dirname(os.path.abspath(__file__)),'preview.sock')
    cam=camera.Camera(512,384,image.Format.FMT_RGB888)
    try:
        cam.set_fps(max(8,min(15,fps)))
        cam.exp_mode(AeMode.Auto)
        if '--hmirror' in opts:cam.hmirror(1)
        if '--vflip' in opts:cam.vflip(1)
        fanout(cam,fd,pipe)
    except BrokenPipeError:pass
    finally:
        cam.close();os.close(fd)
if __name__=='__main__':main()
