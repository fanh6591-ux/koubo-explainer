# e2e.py <wd> <out.mp4>: final video vs ORIGINAL source, audio at middle of every cut segment + video at a few segments
import json,subprocess,sys,numpy as np
wd,out=sys.argv[1:3]; S=json.load(open(f'{wd}/segs.json')); src=f'{wd}/full/src.mov'
H=np.frombuffer(subprocess.run(['ffmpeg','-v','error','-i',out,'-map','0:a:0','-ac','1','-ar','8000','-f','f32le','-'],capture_output=True).stdout,np.float32)
def pcm(p,ss,d): return np.frombuffer(subprocess.run(['ffmpeg','-v','error','-ss',f'{ss:.3f}','-i',p,'-map','0:a:0','-t',str(d),'-ac','1','-ar','8000','-f','f32le','-'],capture_output=True).stdout,np.float32)
off=0;r=[]
for s,e in S:
    t=off+(e-s)/2;a=H[int(t*8000):int(t*8000)+4800];b=pcm(src,s+(e-s)/2-0.2,1.0)
    r.append(round((np.argmax(np.correlate(b,a,'valid'))/8000-0.2)*1000)); off+=e-s
nf=int(subprocess.run(['ffprobe','-v','error','-count_packets','-select_streams','v','-show_entries','stream=nb_read_packets','-of','csv=p=0',out],capture_output=True,text=True).stdout)
print(wd.split('/')[-1],'segments',len(r),'max |audio| ms',max(map(abs,r)),r,'frames',nf,'expected',round(off*30))
