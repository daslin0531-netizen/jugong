from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import studio
if __name__=='__main__':
    app=studio.Studio()
    server=studio.service(app)
    print(studio.URL,flush=True)
    studio.serve(server)
