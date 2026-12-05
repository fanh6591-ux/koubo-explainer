#!/usr/bin/env python3
"""Step 1: prepare a talking-head video for explainer editing.

Usage: prepare.py <video> <workdir> [--words existing_words.json] [--silence-db -42] [--min-pause 0.40]

Produces in <workdir>:
  src.mov          SDR source (HDR iPhone footage is tone-mapped by macOS avconvert; SDR is just linked)
  audio.mp3        mono audio for transcription
  words.json       word-level transcript (讯飞听见 MCP; or copied from --words)
  plan.json        jump-cut plan: segments (frame exact), new total, grade params
  transcript.txt   sentence list "[new_time] text" -- read this to write beats.json
"""
import argparse, json, os, re, subprocess, sys, shutil
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FPS = 30

def sh(*a, **k): return subprocess.run(list(a), check=True, capture_output=True, text=True, **k)

def probe(path):
    out = sh('ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
             'stream=color_transfer,width,height:format=duration', '-of', 'json', path).stdout
    j = json.loads(out); s = j['streams'][0]
    return s.get('color_transfer', ''), float(j['format']['duration'])

def audio_offset(path):
    """audio stream start minus video stream start (s). Photo Booth / re-encoded files often start audio 30-80 ms late."""
    j = json.loads(sh('ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,start_time', '-of', 'json', path).stdout)['streams']
    st = {s['codec_type']: float(s.get('start_time') or 0) for s in j if s['codec_type'] in ('audio', 'video')}
    return round(st.get('audio', 0) - st.get('video', 0), 4)

def align_af(off):
    """ffmpeg -af that makes decoded audio t=0 line up with video t=0"""
    if off > 0.001: return ['-af', f'adelay={off * 1000:.1f}:all=1']
    if off < -0.001: return ['-af', f'atrim=start={-off},asetpts=PTS-STARTPTS']
    return []

def dims(path):
    s = json.loads(sh('ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height:stream_side_data=rotation',
                      '-of', 'json', path).stdout)['streams'][0]
    w, h = s['width'], s['height']
    rot = abs(int(next((d.get('rotation', 0) for d in s.get('side_data_list', [])), 0)))
    return (h, w) if rot in (90, 270) else (w, h)

def face_center(path, w, h):
    """median face centre over 12 sampled frames (OpenCV Haar), in source pixels"""
    import cv2
    cc = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'); dur = probe(path)[1]; hits = []
    for t in np.linspace(dur * 0.03, dur * 0.97, 12):
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t:.2f}', '-i', path, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                             capture_output=True).stdout
        if len(raw) < w * h: continue
        f = cc.detectMultiScale(np.frombuffer(raw[:w * h], np.uint8).reshape(h, w), 1.1, 5, minSize=(h // 6, h // 6))
        if len(f): x, y, fw, fh = max(f, key=lambda r: r[2] * r[3]); hits.append((x + fw / 2, y + fh / 2))
    return tuple(np.median(np.array(hits), 0)) if hits else (w / 2, h * 0.45)

def make_portrait(src, wd, w, h):
    """non-portrait (landscape / square) -> 1080x1920 canvas. Rule from Isaac: keep the ORIGINAL frame shape --
    no cropping to fill, no blurred top/bottom extension. The whole frame is fitted to 1080 wide on a plain dark
    background; cards go above it, subtitles below it."""
    dst = f'{wd}/src.mov'
    bw = 1080; bh = int(round(h * bw / w / 2) * 2)               # block size, original aspect
    y0 = max(560, 1920 - bh - 400)                               # top stays free for cards, ~400px below for subtitles
    s = bw / w; fx, fy = face_center(src, w, h)
    fc = (f'color=c=0x0c0b0a:s=1080x1920:r=30[bg];[0:v]fps=30,scale={bw}:{bh}:flags=lanczos,setsar=1[fg];'
          f'[bg][fg]overlay=0:{y0}:shortest=1,format=yuv420p[v]')
    print(f'non-portrait {w}x{h} -> kept as {bw}x{bh} block at y={y0} (no crop, no blurred fill)')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', src, '-filter_complex', fc, '-map', '[v]', '-map', '0:a:0', '-c:v', 'h264_videotoolbox',
                    '-b:v', '16M', '-c:a', 'copy', dst], check=True)   # copy audio: keep the original A/V relationship
    return {'face': [int(fx * s), int(y0 + fy * s)], 'dy': 0, 'sub_y': y0 + bh + 24, 'block': [0, y0, bw, bh]}

def make_sdr(video, wd):
    """returns (src path, layout hint)"""
    dst = f'{wd}/src.mov'; hint_p = f'{wd}/layout_hint.json'
    if os.path.exists(dst): return dst, (json.load(open(hint_p)) if os.path.exists(hint_p) else {})
    trc, _ = probe(video); src = os.path.abspath(video)
    w, h = dims(video); landscape = w >= h          # landscape or square: keep original shape
    if trc in ('arib-std-b67', 'smpte2084'):
        print(f'HDR ({trc}) detected -> tone-mapping with avconvert (Apple pipeline, matches Photos/QuickLook look)')
        out = f'{wd}/sdr_tmp.mov' if landscape else dst
        subprocess.run(['avconvert', '-s', video, '-p', 'Preset3840x2160', '-o', out, '--replace'], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        src = out
    hint = {}
    if landscape:
        hint = make_portrait(src, wd, w, h); json.dump(hint, open(hint_p, 'w'))
    elif src != dst:
        os.symlink(src, dst)
    return dst, hint

def grade_params(src, block=None):
    """gray-world on low-saturation bright pixels -> gentle WB gains (75% strength) + exposure.
    block=[x,y,w,h]: measure only the video block (a kept-shape source on a dark canvas would otherwise read as underexposed)."""
    dur = probe(src)[1]; samples = []
    for t in np.linspace(dur * 0.1, dur * 0.9, 8):
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t:.2f}', '-i', src, '-frames:v', '1', '-vf', (f'crop={block[2]}:{block[3]}:{block[0]}:{block[1]},' if block else '') + 'scale=270:480',
                              '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
        if len(raw) == 270 * 480 * 3: samples.append(np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(float))
    px = np.concatenate(samples)
    mx, mn = px.max(1), px.min(1); lum = px.mean(1)
    sel = px[((mx - mn) < 0.25 * mx + 8) & (lum > np.percentile(lum, 60))]
    ref = sel.mean(0) if len(sel) > 500 else px.mean(0)
    gains = ref.mean() / ref; gains = 1 + (gains - 1) * 0.75
    exposure = float(np.clip(0.40 / max(0.05, (px @ [0.2126, 0.7152, 0.0722]).mean() / 255), 0.95, 1.25))
    return {'gains': [round(float(g), 4) for g in gains], 'exposure': round(exposure, 3), 'contrast': 0.06}

def cut_plan(audio_wav, total, db, min_pause, pad=0.13, min_keep=0.35):
    err = subprocess.run(['ffmpeg', '-i', audio_wav, '-af', f'silencedetect=noise={db}dB:d={min_pause}', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr
    st = [float(x) for x in re.findall(r'silence_start: ([\d.]+)', err)]
    en = [float(x) for x in re.findall(r'silence_end: ([\d.]+)', err)]
    cuts = [(a + pad, b - pad) for a, b in zip(st, en) if (b - pad) - (a + pad) > 0.15]
    keep = []; cur = 0.0
    for a, b in cuts:
        if a - cur >= min_keep: keep.append([cur, a]); cur = b
        elif keep: keep[-1][1] = a; cur = b
        elif a < 0.2: cur = b
    keep.append([cur, total])
    segs = []; nf = 0
    for a, b in keep:
        if b - a <= 0.1: continue
        sf = round(a * FPS); n = max(1, round((b - a) * FPS))     # frame-exact: src frame sf.., audio sample sf*1600..
        segs.append({'sf': sf, 'a': sf / FPS, 'n': n, 'nf0': nf}); nf += n
    return segs, nf

def write_transcript(words, segs, path):
    def m(t):
        for s in segs:
            if t < s['a']: return s['nf0'] / FPS
            if t <= s['a'] + s['n'] / FPS: return (s['nf0'] + (t - s['a']) * FPS) / FPS
        return segs[-1]['nf0'] / FPS + segs[-1]['n'] / FPS
    lines = []; buf = []
    for w in words:
        buf.append(w)
        if re.search(r'[。？！?!]$', w['t']) or len(''.join(x['t'] for x in buf)) > 60:
            lines.append(f"[{m(buf[0]['s']):6.1f}] {''.join(x['t'] for x in buf)}"); buf = []
    if buf: lines.append(f"[{m(buf[0]['s']):6.1f}] {''.join(x['t'] for x in buf)}")
    open(path, 'w').write('\n'.join(lines) + '\n')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video'); ap.add_argument('workdir'); ap.add_argument('--words')
    ap.add_argument('--silence-db', type=float, default=-42); ap.add_argument('--min-pause', type=float, default=0.40)
    a = ap.parse_args()
    wd = os.path.abspath(a.workdir); os.makedirs(wd, exist_ok=True)
    src, hint = make_sdr(a.video, wd)
    _, total = probe(src)
    if not os.path.exists(f'{wd}/audio16k.wav'):
        sh('ffmpeg', '-y', '-i', src, '-map', '0:a:0', *align_af(audio_offset(src)), '-ac', '1', '-ar', '16000', f'{wd}/audio16k.wav')
        sh('ffmpeg', '-y', '-i', f'{wd}/audio16k.wav', '-b:a', '64k', f'{wd}/audio.mp3')
    if a.words: shutil.copy(a.words, f'{wd}/words.json')
    if not os.path.exists(f'{wd}/words.json'):
        r = subprocess.run([sys.executable, f'{HERE}/transcribe_iflyrec.py', f'{wd}/audio.mp3', f'{wd}/words.json'])
        if r.returncode: sys.exit('transcription failed: start 讯飞听见 desktop app (MCP on :3000) or pass --words')
    words = json.load(open(f'{wd}/words.json'))
    segs, nf = cut_plan(f'{wd}/audio16k.wav', total, a.silence_db, a.min_pause)
    plan = {'fps': FPS, 'src': src, 'orig_total': total, 'frames': nf, 'total': nf / FPS, 'segs': segs, 'grade': grade_params(src, hint.get('block')), 'layout_hint': hint,
            'audio_offset': audio_offset(src)}
    json.dump(plan, open(f'{wd}/plan.json', 'w'), indent=1)
    write_transcript(words, segs, f'{wd}/transcript.txt')
    print(f'segments {len(segs)}  {total:.1f}s -> {nf / FPS:.1f}s  grade {plan["grade"]}')
    print(f'next: write {wd}/beats.json (see references/beats.md), then fetch_images.py and render.py')

if __name__ == '__main__':
    main()
