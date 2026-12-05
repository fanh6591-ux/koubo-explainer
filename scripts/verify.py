#!/usr/bin/env python3
"""Step 5: verify a rendered explainer: A/V sync against the source + a contact sheet.

Usage: verify.py <workdir> <out.mp4>
 - audio: cross-correlates 1s of output audio with the mapped source position at 5 points (expect ~0 ms)
 - video: for frames inside full-frame beats, compares the speaker region with source frames -4..+4 (expect offset 0)
 - writes <workdir>/preview/final_sheet.jpg (one frame every ~20s)
"""
import json, os, sys, subprocess
import numpy as np

FPS = 30
def pcm(path, ss, d):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{ss:.3f}', '-i', path, '-map', '0:a:0', '-t', f'{d}', '-ac', '1', '-ar', '8000',
                        '-f', 'f32le', '-'], capture_output=True).stdout
    return np.frombuffer(r, np.float32)

def gray(path, ss, n, vf):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{ss:.4f}', '-i', path, '-map', '0:v:0', '-vf', vf, '-frames:v', str(n),
                        '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], capture_output=True).stdout
    return np.frombuffer(r, np.uint8).reshape(n, -1).astype(float)

def main(wd, out):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import render
    doc = render.Doc(wd); plan = doc.plan; src = plan['src']; ok = True
    def src_frame(fi):
        for g in plan['segs']:
            if fi < g['nf0'] + g['n']: return g['sf'] + fi - g['nf0'], g
    print('audio sync:')
    longs = [g for g in plan['segs'] if g['n'] >= 48]          # window must sit inside one jump-cut segment
    for u in (0.05, 0.3, 0.5, 0.7, 0.95):
        g = min(longs, key=lambda g: abs(g['nf0'] - doc.NF * u)); fi = g['nf0'] + (g['n'] - 30) // 2; sf, _ = src_frame(fi)
        a = pcm(out, fi / FPS, 1.0); b = pcm(src, sf / FPS - 0.2, 1.4)
        lag = (np.argmax(np.correlate(b, a, 'valid')) / 8000 - 0.2) * 1000
        print(f'  t={fi / FPS:6.1f}s  offset {lag:+.1f} ms'); ok &= abs(lag) < 20
    print('video sync (full-frame beats only):')
    fulls = [b for b in doc.beats if render.MODE[b['type']] == 'full' and b['type'] != 'face' and b['e'] - b['t'] > 4]
    for b in fulls[:: max(1, len(fulls) // 4)][:4]:
        t = b['t'] + 2.0; fi = int(t * FPS); sf, g = src_frame(fi)
        R = render.Renderer(doc); si = plan['segs'].index(g); k = R.beat_at(t)           # same zoom rule as render.frame()
        z = R.zs[(si + k) % 4] + min(0.05, 0.01 * (t - max(g['nf0'] / FPS, doc.beats[k]['t'])))
        import cv2
        def rgb(path, ss, n):
            # -copyts + select on pts: frame-exact (plain -ss can land one frame off and cause false +-1 reports)
            r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0, ss - 1):.4f}', '-copyts', '-i', path, '-map', '0:v:0',
                                '-vf', f'select=gte(t\\,{ss - 0.005:.4f})', '-fps_mode', 'passthrough', '-frames:v', str(n),
                                '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
            return np.frombuffer(r, np.uint8).reshape(n, 1920, 1080, 3)
        cy = render.FACE[1] + render.DY - 45                  # speaker band (portrait: 780-1150; landscape block: around the block centre)
        reg = lambda im: cv2.resize(cv2.cvtColor(np.ascontiguousarray(im[cy - 185:cy + 185]), cv2.COLOR_RGB2GRAY), (108, 37)).astype(float)
        a = reg(rgb(out, fi / FPS, 1)[0])
        bs = [reg(cv2.warpAffine(cv2.LUT(f, R.lut), render.speaker_full_affine(z), (1080, 1920))) for f in rgb(src, (sf - 4) / FPS, 9)]
        errs = [np.abs(a - x).mean() for x in bs]; off = int(np.argmin(errs)) - 4
        print(f'  t={t:6.1f}s  best frame offset {off:+d}'); ok &= abs(off) <= 1
    os.makedirs(f'{wd}/preview', exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', out, '-vf', "select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,20)',scale=200:-1,tile=10x3",
                    '-frames:v', '1', '-fps_mode', 'vfr', f'{wd}/preview/final_sheet.jpg'])
    print('sheet', f'{wd}/preview/final_sheet.jpg'); print('SYNC OK' if ok else 'SYNC PROBLEM')

if __name__ == '__main__':
    main(os.path.abspath(sys.argv[1]), sys.argv[2])
