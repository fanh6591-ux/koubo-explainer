# usage: hl.py <wd> pick.json [--cut]   pick.json = [[start_phrase, end_phrase], ...]
import json,re,sys,subprocess
wd=sys.argv[1]; SEG=json.load(open(sys.argv[2]))
W=json.load(open(f'{wd}/full/words.json'))
txt='';idx=[]
for k,w in enumerate(W):
    for ch in w['t']: txt+=ch; idx.append(k)
cl=lambda s: re.sub(r'[，。？！、,.?!\s]','',s)
C='';cidx=[]
for i,ch in enumerate(txt):
    if cl(ch): C+=ch; cidx.append(idx[i])
S=[];pos=0
for a,b in SEG:
    i0=C.find(cl(a),pos)
    if i0<0: i0=C.find(cl(a))   # allow an out-of-order cold open
    assert i0>=0,('start',a)
    i1=C.find(cl(b),i0); assert i1>=0,('end',b); i1+=len(cl(b))-1
    k0,k1=cidx[i0],cidx[i1]
    s0=W[k0]['s']-0.15; e0=W[k1]['e']+0.35
    if k0>0: s0=max(s0,W[k0-1]['e']+0.01)
    if k1+1<len(W): e0=min(e0,max(W[k1]['e']+0.08,W[k1+1]['s']-0.02))
    s=(s0*30//1)/30; e=-(-e0*30//1)/30
    S.append([s,e]); pos=i1
    print(f'{s:8.2f} {e:8.2f} {e-s:5.1f}  {a[:10]} … {b[-10:]}')
print('total',round(sum(e-s for s,e in S),1))
json.dump(S,open(f'{wd}/segs.json','w'))
if '--cut' in sys.argv:
    SR=int(subprocess.run(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=sample_rate','-of','csv=p=0',f'{wd}/full/src.mov'],capture_output=True,text=True).stdout)
    AST=float(subprocess.run(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=start_time','-of','csv=p=0',f'{wd}/full/src.mov'],capture_output=True,text=True).stdout or 0)  # audio stream start offset
    fc=[];cat=''
    for k,(s,e) in enumerate(S):
        d=e-s
        f0,f1=round(s*30),round(e*30)   # frame-exact: video by frame index, audio by sample index (SR/30 per frame)
        fc.append(f"[0:v]trim=start_frame={f0}:end_frame={f1},setpts=PTS-STARTPTS[v{k}];[0:a:0]atrim=start_sample={max(0,round((f0/30-AST)*SR))}:end_sample={round((f1/30-AST)*SR)},asetpts=PTS-STARTPTS,afade=t=in:d=0.04,afade=t=out:st={d-0.06:.3f}:d=0.06[a{k}]")
        cat+=f'[v{k}][a{k}]'
    fc.append(f"{cat}concat=n={len(S)}:v=1:a=1[v][a]")
    subprocess.run(['ffmpeg','-v','error','-y','-i',f'{wd}/full/src.mov','-filter_complex',';'.join(fc),'-map','[v]','-map','[a]',
      '-c:v','h264_videotoolbox','-b:v','30M','-pix_fmt','yuv420p','-c:a','aac','-b:a','256k',f'{wd}/highlights.mov'],check=True)
    out=[];off=0
    for s,e in S:
        for w in W:
            if w['s']>=s-0.05 and w['e']<=e+0.05 and w['e']>s+0.04: out.append(dict(t=w['t'],s=round(max(0,w['s']-s)+off,3),e=round(w['e']-s+off,3)))
        off+=e-s
    json.dump(out,open(f'{wd}/hl_words.json','w'),ensure_ascii=False); print(len(out),'words',round(off,2),'s')
