#!/usr/bin/env python3
"""Step 4: render the explainer video from <workdir>/plan.json + beats.json + assets/.

Usage:
  render.py <workdir> [--out out.mp4] [--jobs 8]      full render (parallel chunks, frame-exact audio)
  render.py <workdir> --still 12.5 40 88 ...           preview stills -> <workdir>/preview/st_<t>.jpg + sheet.jpg

Look: "archive notebook" editorial style -- ruled cream paper cards with red labels, stamps, strike-throughs,
check marks, 2x2 word tiles, count-up numbers / falling curves, full-bleed archive photos with torn caption
cards, and the speaker shrinking into a taped polaroid. Speaker stays full-frame (shifted down) for note/tiles.
"""
import json, os, sys, math, re, subprocess
from functools import lru_cache
import numpy as np, cv2
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H, FPS = 1080, 1920, 30
FONT = '/System/Library/Fonts/Hiragino Sans GB.ttc'
MONO = '/System/Library/Fonts/Menlo.ttc'
PAPER = (239, 233, 219); INK = (30, 28, 26); RED = (196, 38, 34); MUTE = (118, 110, 100)
RULE = (196, 206, 220); MARGIN = (226, 140, 130); YEL = (255, 212, 84); WHITE = (255, 255, 255); DARKBG = (20, 18, 17)
DY = 200                      # speaker shifted down in full mode -> room for cards on top
TAB_Y = 112                   # chapter tabs line (kept well below the phone status/UI area)
CARD_Y = 196                  # top of storyboard cards
FACE_ZOOM = 0.14              # extra zoom for the opening 'face' beat (big face, no shift)
FACE = (540, 810)             # face anchor in source (portrait 1080x1920 framing)
PIP_CROP = (90, 420, 900, 960)  # source rect used inside the polaroid (head & shoulders)
POL = dict(x=700, y=930, w=330, h=410, pad=15, bottom=75, angle=3.0)
AN = 9                        # animation frames

_fc = {}
def F(size, w=6):
    k = (size, w)
    if k not in _fc:
        _fc[k] = ImageFont.truetype(MONO, size) if w == 'mono' else ImageFont.truetype(FONT, size, index=2 if w == 6 else 0)
    return _fc[k]
_d0 = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
def tl(s, f): return _d0.textlength(s, font=f)
def fit(s, size, maxw, w=6):
    while size > 22 and tl(s, F(size, w)) > maxw: size -= 2
    return F(size, w)
def ease(p): p = min(1, max(0, p)); return 1 - (1 - p) ** 3
def ease_back(p):
    p = min(1, max(0, p)); c1 = 1.70158; return 1 + (c1 + 1) * (p - 1) ** 3 + c1 * (p - 1) ** 2
def eio(p): p = min(1, max(0, p)); return p * p * (3 - 2 * p)

def blend(dst, src, x, y, a=1.0):
    h, w = src.shape[:2]; x, y = int(x), int(y)
    x0, y0, x1, y1 = max(0, x), max(0, y), min(dst.shape[1], x + w), min(dst.shape[0], y + h)
    if x0 >= x1 or y0 >= y1 or a <= 0.003: return
    s = src[y0 - y:y1 - y, x0 - x:x1 - x]
    al = s[..., 3:4].astype(np.float32) * (a / 255.0)
    reg = dst[y0:y1, x0:x1, :3]
    reg[:] = (s[..., :3] * al + reg * (1 - al)).astype(np.uint8)

# =============================== load & resolve ===============================
class Doc:
    def __init__(s, wd):
        s.wd = wd
        s.plan = json.load(open(f'{wd}/plan.json')); s.B = json.load(open(f'{wd}/beats.json'))
        global FACE, DY, PIP_CROP
        lay = {**s.plan.get('layout_hint', {}), **s.B.get('layout', {})}   # prepare.py hint (e.g. landscape reframe) < beats.json
        s.sub_y = int(lay.get('sub_y', 1415))
        if 'face' in lay: FACE = tuple(lay['face'])
        if 'dy' in lay: DY = int(lay['dy'])
        PIP_CROP = (FACE[0] - 450, FACE[1] - 390, 900, 960)
        if 'block' in lay:                       # non-portrait source kept as a block: polaroid crop must stay inside it
            bx, by, bw, bh = lay['block']; ch = min(960, bh); cw = ch * 900 / 960
            cx = min(max(bx, FACE[0] - cw / 2), bx + bw - cw); cy = min(max(by, FACE[1] - ch * 0.4), by + bh - ch)
            PIP_CROP = (cx, cy, cw, ch)
        s.names = lay.get('names', [])            # [{t0, t1, tags: [[name, x, y], ...]}]: name tags pinned to source-frame points
        s.cover = int(lay.get('cover_frames', 0))  # first N source frames are an embedded cover (CapCut export) -> hold frame N
        s.mask = lay.get('mask_band')            # [y0, y1] of burned-in subtitles in the source -> frosted dark bar
        if s.mask:                               # keep the polaroid crop above the bar
            bot = min(PIP_CROP[1] + PIP_CROP[3], s.mask[0] - 40); PIP_CROP = (PIP_CROP[0], bot - PIP_CROP[3], PIP_CROP[2], PIP_CROP[3])
        s.words = json.load(open(f'{wd}/words.json'))
        s.segs = s.plan['segs']; s.NF = s.plan['frames']; s.T = s.NF / FPS
        s.txt = ''; s.idx = []
        for i, w in enumerate(s.words):
            for ch in w['t']: s.txt += ch; s.idx.append(i)
        s.credits = json.load(open(f'{wd}/assets/credits.json')) if os.path.exists(f'{wd}/assets/credits.json') else {}
        s.resolve(); s.build_subs()

    def o2n(s, t):
        for g in s.segs:
            if t < g['a']: return g['nf0'] / FPS
            if t <= g['a'] + g['n'] / FPS: return (g['nf0'] + (t - g['a']) * FPS) / FPS
        return s.T

    def find(s, phrase, start):
        p = s.txt.find(phrase, start)
        if p < 0: raise SystemExit(f'anchor not found (after char {start}): {phrase!r}')
        return p, s.o2n(s.words[s.idx[p]]['s'])

    def resolve(s):
        cur = 0; beats = []
        for b in s.B['beats']:
            pos, t = s.find(b['at'], cur); cur = pos
            b = json.loads(json.dumps(b)); b['t'] = t
            def sub(o):                                  # nested anchors: searched forward from the beat anchor
                if isinstance(o, dict) and 'at' in o and o is not b:
                    o['t'] = max(t, s.find(o['at'], pos)[1])
                    if isinstance(o.get('strike'), str): o['strike_t'] = max(o['t'], s.find(o['strike'], pos)[1])
                for v in (o.values() if isinstance(o, dict) else o if isinstance(o, list) else []):
                    if isinstance(v, (dict, list)): sub(v)
            sub(b); beats.append(b)
        for i, b in enumerate(beats): b['e'] = beats[i + 1]['t'] if i + 1 < len(beats) else s.T
        s.beats = beats
        cur = 0; s.tabs = []
        for tb in s.B.get('tabs', []):
            pos, t = s.find(tb['at'], cur); cur = pos; s.tabs.append({'t': t, 'label': tb['label']})

    def build_subs(s):
        PUNCT = '，。？！、；：,?!'
        raw, buf = [], []
        def flush():
            if buf: raw.append({'s': buf[0]['s'], 'e': buf[-1]['e'], 't': ''.join(w['t'] for w in buf)}); buf.clear()
        for w in s.words:
            if buf and w['s'] - buf[-1]['e'] > 0.7: flush()
            buf.append(w); txt = ''.join(x['t'] for x in buf)
            if any(w['t'].endswith(p) for p in PUNCT) and len(txt) >= 4: flush()
            elif len(txt) >= 14: flush()
        flush()
        lines = []
        for L in raw:
            if lines and len(re.sub(f'[{PUNCT}]', '', L['t'])) <= 3 and len(lines[-1]['t']) + len(L['t']) <= 16 and L['s'] - lines[-1]['e'] < 0.5:
                lines[-1]['t'] += L['t']; lines[-1]['e'] = L['e']
            else: lines.append(dict(L))
        full = '\u0001'.join(l['t'] for l in lines)
        for a, b in s.B.get('fixes', []):
            full = full.replace(a, b)
            for k in range(1, len(a)):
                kk = min(k, len(b)); full = full.replace(a[:k] + '\u0001' + a[k:], b[:kk] + '\u0001' + b[kk:])
        texts = full.split('\u0001')
        for sf in s.B.get('scoped_fixes', []):
            lim = s.words[s.idx[s.txt.find(sf['until'])]]['s']
            for i, l in enumerate(lines):
                if l['s'] < lim: texts[i] = texts[i].replace(sf['from'], sf['to'])
        s.subs = []
        for i, (l, tx) in enumerate(zip(lines, texts)):
            tx = tx.rstrip('，。、；：,').replace('，', ' ').replace('。', ' ').strip()
            st = s.o2n(l['s']); nx = s.o2n(lines[i + 1]['s']) if i + 1 < len(lines) else s.T
            if tx: s.subs.append({'s': st, 'e': min(nx, s.o2n(l['e']) + 0.6), 't': tx})
        s.kw = sorted(s.B.get('keywords', []), key=len, reverse=True)

MODE = {'hook': 'full', 'note': 'full', 'tiles': 'full', 'plain': 'full', 'face': 'full', 'photo': 'pip', 'stat': 'full', 'title': 'full'}

# =============================== paper / card primitives ===============================
@lru_cache(maxsize=8)
def grain(w, h, seed=1):
    rng = np.random.default_rng(seed); return rng.normal(0, 5.5, (h, w, 1)).astype(np.float32)

def paper(w, h, ruled=True, torn=False, row=72, top=96):
    a = np.zeros((h, w, 4), np.float32); a[..., :3] = PAPER; a[..., 3] = 255
    a[..., :3] += grain(w, h)
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), 'RGBA'); d = ImageDraw.Draw(im)
    if ruled:
        for y in range(top, h - 10, row): d.line((0, y, w, y), fill=RULE + (255,), width=2)
        d.line((54, 0, 54, h), fill=MARGIN + (255,), width=2)
    if torn:  # ragged bottom & right edge
        rng = np.random.default_rng(7); m = Image.new('L', (w, h), 255); md = ImageDraw.Draw(m)
        pts = [(0, h)] + [(x, h - 4 - int(rng.integers(0, 12))) for x in range(0, w + 12, 12)] + [(w, h)]
        md.polygon(pts, fill=0)
        im.putalpha(Image.fromarray(np.minimum(np.array(im)[..., 3], np.array(m))))
    return im

def shadowed(im, r=18, off=10, alpha=150):
    w, h = im.size; out = Image.new('RGBA', (w + 2 * r, h + 2 * r + off), (0, 0, 0, 0))
    sh = Image.new('RGBA', out.size, (0, 0, 0, 0)); sh.paste((0, 0, 0, alpha), (r, r + off, r + w, r + off + h), mask=im.split()[3])
    out.alpha_composite(sh.filter(ImageFilter.GaussianBlur(r / 2))); out.alpha_composite(im, (r, r))
    return out, r

def label(d, x, y, text, size=26):
    d.text((x, y), text, font=F(size, 3), fill=RED + (255,))

def stamp_img(text, size=54):
    f = F(size); w = int(tl(text, f)) + 56; h = size + 44
    im = Image.new('RGBA', (w, h), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.rounded_rectangle((3, 3, w - 4, h - 4), 10, outline=RED + (235,), width=6)
    d.text((28, 16), text, font=f, fill=RED + (235,))
    a = np.array(im); rng = np.random.default_rng(3)                    # ink wear
    a[..., 3] = (a[..., 3] * (rng.random(a.shape[:2]) > 0.12)).astype(np.uint8)
    return Image.fromarray(a).rotate(8, expand=True, resample=Image.BICUBIC)

def check_mark(d, x, y, s=30):
    d.line([(x, y + s * 0.55), (x + s * 0.38, y + s * 0.9), (x + s, y + s * 0.1)], fill=RED + (255,), width=6, joint='curve')

# Card = dict(base=np RGBA, full=np RGBA, ops=[...], x, y)   ops kinds: wipe / strike / cross / count / curve / pop
def card_note(b, x=40, y=CARD_Y, w=1000):
    lines = b.get('lines', []); row = 72
    hts = [96 if l.get('style') in ('big', 'bigred') else row for l in lines]
    h = max(96 + sum(hts) + 30, 96 + row * 3 + 20)
    base = paper(w, h); d = ImageDraw.Draw(base); label(d, 80, 34, b.get('label', ''))
    full = base.copy(); fd = ImageDraw.Draw(full); ops = []; yy = 96
    for l, lh in zip(lines, hts):
        st = l.get('style', ''); big = st in ('big', 'bigred')
        f = fit(l['text'], 60 if big else 40, w - (128 if st == 'check' else 80) - 30); col = RED if st in ('red', 'bigred') else (MUTE if st == 'mute' else INK)
        tx = 80; ty = yy + (lh - f.size) // 2 - 6
        if st == 'check': check_mark(fd, 80, ty + 6); tx = 128
        if st == 'quote': f = fit(l['text'], 40, w - 110, 3)
        fd.text((tx, ty), l['text'], font=f, fill=col + (255,))
        tw = tl(l['text'], f)
        ops.append({'k': 'wipe', 'box': (70, yy + 4, int(tx + tw + 10), yy + lh - 2), 't': l['t']})
        if l.get('strike_t') is not None:
            ops.append({'k': 'strike', 'x0': tx - 4, 'x1': tx + tw + 6, 'y': ty + f.size // 2 + 8, 't': l['strike_t']})
        yy += lh
    return {'base': np.array(base), 'full': np.array(full), 'ops': ops, 'x': x, 'y': y, 'stamp': b.get('stamp')}

def card_tiles(b, x=40, y=CARD_Y, w=1000):
    tiles = b['tiles']; cols = 2; tw_, th = 440, 170 if any(t.get('small') for t in tiles) else 140
    rows = (len(tiles) + 1) // 2; h = 96 + rows * (th + 22) + 20
    base = paper(w, h, ruled=False); d = ImageDraw.Draw(base); label(d, 40, 30, b.get('label', ''))
    full = base.copy(); fd = ImageDraw.Draw(full); ops = []
    for i, t in enumerate(tiles):
        cx = 40 + (i % cols) * (tw_ + 40); cy = 90 + (i // cols) * (th + 22)
        fd.rectangle((cx, cy, cx + tw_, cy + th), fill=(250, 247, 238, 255), outline=(210, 200, 185, 255), width=2)
        col = RED if t.get('color') == 'red' else INK
        fd.text((cx + 28, cy + 22), t['big'], font=F(62), fill=col + (255,))
        if t.get('small'): fd.text((cx + 30, cy + 112), t['small'], font=F(28, 3), fill=MUTE + (255,))
        ops.append({'k': 'wipe', 'box': (cx - 2, cy - 2, cx + tw_ + 3, cy + th + 3), 't': t['t'], 'fade': True})
        if t.get('cross'):
            ops.append({'k': 'cross', 'box': (cx + 14, cy + 14, cx + tw_ - 14, cy + th - 14), 't': t['t'] + 0.7})
    return {'base': np.array(base), 'full': np.array(full), 'ops': ops, 'x': x, 'y': y, 'stamp': b.get('stamp')}

def card_title(b, x=40, y=CARD_Y + 10, w=1000):
    lines = b['big'].split('\n'); bf = F(104 if max(len(l) for l in lines) <= 8 else 76)
    h = 100 + len(lines) * int(bf.size * 1.22) + (64 if b.get('en') else 0) + (80 if b.get('sub') else 20) + 10
    base = paper(w, h, ruled=False); d = ImageDraw.Draw(base); label(d, 50, 36, b.get('label', ''))
    full = base.copy(); fd = ImageDraw.Draw(full); yy = 92; ops = []
    for ln in lines: d.text((50, yy), ln, font=bf, fill=INK + (255,)); fd.text((50, yy), ln, font=bf, fill=INK + (255,)); yy += int(bf.size * 1.22)
    if b.get('en'):
        d.text((54, yy), b['en'], font=F(46), fill=INK + (255,)); fd.text((54, yy), b['en'], font=F(46), fill=INK + (255,)); yy += 64
    if b.get('sub'):
        sb = b['sub'] if isinstance(b['sub'], dict) else {'text': b['sub'], 't': b['t']}
        sf_ = fit(sb['text'], 38, w - 100); fd.text((54, yy + 14), sb['text'], font=sf_, fill=MUTE + (255,))
        ops.append({'k': 'wipe', 'box': (44, yy + 6, int(64 + tl(sb['text'], sf_)), yy + 66), 't': sb['t']})
    return {'base': np.array(base), 'full': np.array(full), 'ops': ops, 'x': x, 'y': y, 'stamp': b.get('stamp')}

def card_stat(b, x=40, y=CARD_Y + 10, w=1000):
    h = 520 if b['kind'] == 'line' else 470
    base = paper(w, h, ruled=False); d = ImageDraw.Draw(base); label(d, 50, 36, b.get('label', ''), 26)
    a = np.array(base); gy = np.arange(h)[:, None]; gx = np.arange(w)[None, :]          # faint graph grid
    a[((gy % 40 == 0) | (gx % 40 == 0)) & (gy > 80)] = (*[c - 14 for c in PAPER], 255); base = Image.fromarray(a)
    d = ImageDraw.Draw(base); label(d, 50, 36, b.get('label', ''), 26)
    ops = []
    if b['kind'] == 'number':
        ops.append({'k': 'count', 't': b['t'], 'value': b['value'], 'unit': b.get('unit', ''), 'xy': (60, 110)})
        d.text((64, 380), b.get('caption', ''), font=F(44), fill=INK + (255,))
    else:
        x0, y0, x1, y1 = 90, 130, 930, 420
        d.line((x0, y1, x1, y1), fill=INK + (255,), width=3); d.line((x0, y0, x0, y1), fill=INK + (255,), width=3)
        d.text((x1 - 70, y1 + 14), '时间', font=F(28, 3), fill=MUTE + (255,))
        d.text((x0 + 14, y0 - 8), '激素 / 新鲜感', font=F(30), fill=INK + (255,))
        pts = [(x0 + (x1 - x0) * u, y0 + 30 + (y1 - y0 - 50) * (1 / (1 + math.exp(-9 * (u - 0.45))))) for u in np.linspace(0, 1, 60)]
        ops.append({'k': 'curve', 'pts': pts, 't': b['t'] + 0.3, 'dur': 2.2})
        d.text((x0 + 10, y1 + 40), b.get('caption', ''), font=F(36), fill=INK + (255,))
        if b.get('note'):
            ops.append({'k': 'note', 't': b['note']['t'], 'text': b['note']['text'], 'xy': (560, 170)})
    return {'base': np.array(base), 'full': np.array(base), 'ops': ops, 'x': x, 'y': y, 'stamp': b.get('stamp')}

def card_caption(b, x=30, y=None, w=640):
    lines = b.get('lines', [])
    h = 70 + 70 + (48 if b.get('sub') else 0) + len(lines) * 52 + 30
    base = paper(w, h, ruled=False, torn=True); d = ImageDraw.Draw(base); label(d, 34, 26, b.get('meta', ''), 24)
    d.text((34, 66), b['title'], font=fit(b['title'], 52, w - 60), fill=INK + (255,)); yy = 140
    if b.get('sub'): d.text((36, yy), b['sub'], font=F(30, 3), fill=MUTE + (255,)); yy += 48
    full = base.copy(); fd = ImageDraw.Draw(full); ops = []
    for l in lines:
        col = RED if l.get('style') == 'red' else INK; f = fit(l['text'], 34, w - 70)
        fd.text((36, yy + 6), l['text'], font=f, fill=col + (255,))
        tw = tl(l['text'], f)
        ops.append({'k': 'wipe', 'box': (30, yy, int(46 + tw), yy + 50), 't': l['t']})
        if l.get('strike_t') is not None: ops.append({'k': 'strike', 'x0': 32, 'x1': 40 + tw, 'y': yy + 28, 't': l['strike_t']})
        yy += 52
    return {'base': np.array(base), 'full': np.array(full), 'ops': ops, 'x': x, 'y': 1250 - h if y is None else y, 'stamp': b.get('stamp')}

def card_hook(b):
    c = card_title({'label': '本期', 'big': b['big'], 'sub': {'text': b['sub'], 't': b['t'] + 0.6}, 't': b['t']}, y=CARD_Y + 10)
    c['stamp'] = {'text': '本期问题', 't': b['t'] + 1.2}
    return c

def make_card(b):
    t = b['type']
    if t == 'note': return card_note(b)
    if t == 'tiles': return card_tiles(b)
    if t == 'title': return card_title(b)
    if t == 'stat': return card_stat(b)
    if t == 'photo': return card_caption(b)
    if t == 'hook': return card_hook(b)
    return None

@lru_cache(maxsize=4)
def stamp_np(text): return np.array(stamp_img(text))

def card_frame(c, t):
    """compose a card's current state (np RGBA)"""
    img = c['base'].copy(); full = c['full']
    for o in c['ops']:
        p = (t - o['t']) * FPS / AN
        if p <= 0: continue
        k = o['k']
        if k == 'wipe':
            x0, y0, x1, y1 = o['box']
            if o.get('fade'):
                a = ease(p); img[y0:y1, x0:x1] = (full[y0:y1, x0:x1] * a + img[y0:y1, x0:x1] * (1 - a)).astype(np.uint8)
            else:
                xe = int(x0 + (x1 - x0) * ease(p)); img[y0:y1, x0:xe] = full[y0:y1, x0:xe]
        elif k == 'strike':
            q = ease(p * AN / 7); xe = int(o['x0'] + (o['x1'] - o['x0']) * q)
            cv2.line(img, (int(o['x0']), int(o['y'])), (xe, int(o['y'])), RED + (255,), 6, cv2.LINE_AA)
        elif k == 'cross':
            x0, y0, x1, y1 = o['box']; q1 = ease(p * 2); q2 = ease(p * 2 - 1)
            cv2.line(img, (x0, y0), (int(x0 + (x1 - x0) * q1), int(y0 + (y1 - y0) * q1)), RED + (255,), 9, cv2.LINE_AA)
            if q2 > 0: cv2.line(img, (x1, y0), (int(x1 - (x1 - x0) * q2), int(y0 + (y1 - y0) * q2)), RED + (255,), 9, cv2.LINE_AA)
        elif k == 'count':
            q = ease((t - o['t']) / 1.2); v = o['value'] * q
            pim = Image.new('RGBA', (900, 240), (0, 0, 0, 0)); pd = ImageDraw.Draw(pim)
            s = f'{int(round(v))}'; f = F(200); pd.text((0, 0), s, font=f, fill=RED + (255,))
            pd.text((tl(s, f) + 16, 100), o['unit'], font=F(90), fill=RED + (255,))
            x, y = o['xy']; blend(img, np.array(pim), x, y)
        elif k == 'curve':
            q = min(1, max(0, (t - o['t']) / o['dur'])); n = max(2, int(len(o['pts']) * ease(q)))
            cv2.polylines(img, [np.array(o['pts'][:n], np.int32)], False, RED + (255,), 8, cv2.LINE_AA)
        elif k == 'note':
            a = ease(p); pim = Image.new('RGBA', (420, 110), (0, 0, 0, 0)); pd = ImageDraw.Draw(pim)
            pd.text((60, 30), o['text'], font=F(44), fill=RED + (255,))
            pd.line([(25, 90), (25, 20)], fill=RED + (255,), width=7); pd.polygon([(10, 34), (25, 8), (40, 34)], fill=RED + (255,))
            blend(img, np.array(pim), o['xy'][0], o['xy'][1] + int(30 * (1 - a)), a)
    return img

# =============================== speaker / photo / polaroid ===============================
def grade_lut(g):
    x = np.arange(256, dtype=np.float32) / 255
    out = []
    for gain in g['gains']:
        y = np.clip(x * gain * g['exposure'], 0, 1)
        y = y + g.get('contrast', 0.05) * np.sin(np.pi * (y - 0.5)) * 0.5 * (4 * y * (1 - y))
        out.append(np.clip(y * 255, 0, 255).astype(np.uint8))
    return np.stack(out, 1)[:, None, :]          # (256,1,3) for cv2.LUT

def frost_band(src, y0, y1, fe=30):
    a = src[y0 - fe:y1 + fe].astype(np.float32)
    blur = cv2.GaussianBlur(a, (0, 0), sigmaX=60, sigmaY=14) * 0.26
    w = np.ones(y1 - y0 + 2 * fe, np.float32); r = np.linspace(0, 1, fe); w[:fe] = r; w[-fe:] = r[::-1]
    w = w[:, None, None]; src = src.copy(); src[y0 - fe:y1 + fe] = (blur * w + a * (1 - w)).astype(np.uint8)
    return src

def speaker_full_affine(z, dy=None):
    # scale z around FACE, then shift down by dy (default DY)
    dy = DY if dy is None else dy
    return np.float32([[z, 0, FACE[0] - z * FACE[0]], [0, z, FACE[1] + dy - z * FACE[1]]])

@lru_cache(maxsize=1)
def polaroid_frame():
    w, h, pad, bot = POL['w'], POL['h'], POL['pad'], POL['bottom']
    im = Image.new('RGBA', (w, h), (248, 246, 240, 255)); d = ImageDraw.Draw(im)
    a = np.array(im).astype(np.float32); a[..., :3] += grain(w, h, 5)[..., :] * 0.6; im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    return im

@lru_cache(maxsize=1)
def tape():
    im = Image.new('RGBA', (150, 46), (232, 220, 180, 170)); return np.array(im.rotate(-4, expand=True))

def draw_speaker(fr, src, p, z, dy=None):
    """p=0 full-frame (shifted), p=1 inside polaroid"""
    pw, ph = POL['w'] - 2 * POL['pad'], POL['h'] - POL['pad'] - POL['bottom']
    if p <= 0.001:
        cv2.warpAffine(src, speaker_full_affine(z, dy), (W, H), dst=fr, borderMode=cv2.BORDER_TRANSPARENT); return
    # rect interpolation: screen-visible source rect (full) -> PIP_CROP; dest rect: full screen -> polaroid window
    zx = z; fx0 = FACE[0] - FACE[0] / zx; fy0 = FACE[1] - (FACE[1] + (DY if dy is None else dy)) / zx
    full_src = (fx0, fy0, W / zx, H / zx); full_dst = (0, 0, W, H)
    px, py = POL['x'] + POL['pad'], POL['y'] + POL['pad']
    q = eio(p)
    L = lambda a, b: a + (b - a) * q
    dx, dy, dw, dh = [L(a, b) for a, b in zip(full_dst, (px, py, pw, ph))]
    cx = L(full_src[0] + full_src[2] / 2, PIP_CROP[0] + PIP_CROP[2] / 2); cy = L(full_src[1] + full_src[3] / 2, PIP_CROP[1] + PIP_CROP[3] / 2)
    cw = L(full_src[2], PIP_CROP[2]); ch = cw * dh / dw
    sx = dw / cw
    M = np.float32([[sx, 0, -(cx - cw / 2) * sx], [0, sx, -(cy - ch / 2) * sx]])
    iw, ih = max(2, int(dw)), max(2, int(dh))
    patch = cv2.warpAffine(src, M, (iw, ih), borderValue=(0, 0, 0))
    if q < 0.85:
        blend(fr, np.dstack([patch, np.full(patch.shape[:2], 255, np.uint8)]), dx, dy); return
    # polaroid: frame + photo, rotated, with shadow & tape
    a = (q - 0.85) / 0.15
    pol = np.array(polaroid_frame()).copy()
    pol[POL['pad']:POL['pad'] + ph, POL['pad']:POL['pad'] + pw, :3] = patch if (iw, ih) == (pw, ph) else cv2.resize(patch, (pw, ph))
    ang = POL['angle'] * a
    M2 = cv2.getRotationMatrix2D((POL['w'] / 2 + 20, POL['h'] / 2 + 20), ang, 1.0)
    big = np.zeros((POL['h'] + 40, POL['w'] + 40, 4), np.uint8); big[20:20 + POL['h'], 20:20 + POL['w']] = pol
    shadow = np.zeros_like(big); shadow[..., 3] = cv2.GaussianBlur(big[..., 3], (0, 0), 9) * 0.55
    shadow = cv2.warpAffine(shadow, M2, (big.shape[1], big.shape[0]))
    rot = cv2.warpAffine(big, M2, (big.shape[1], big.shape[0]), flags=cv2.INTER_LINEAR)
    blend(fr, shadow, POL['x'] - 14, POL['y'] - 6, a)
    blend(fr, rot, POL['x'] - 20, POL['y'] - 20)
    blend(fr, tape(), POL['x'] + POL['w'] / 2 - 75, POL['y'] - 24, a)

@lru_cache(maxsize=3)
def photo_np(path, fy=0.3):
    im = Image.open(path).convert('RGB'); tw, th = int(W * 1.08), int(H * 1.08)
    s = max(tw / im.width, th / im.height); im = im.resize((int(im.width * s) + 1, int(im.height * s) + 1), Image.LANCZOS)
    l = (im.width - tw) // 2; t = max(0, int((im.height - th) * fy)); im = im.crop((l, t, l + tw, t + th))
    a = np.array(im).astype(np.float32)
    a = a * 0.86 + np.array([20, 16, 10]) * 0.14                     # warm archival tone, slight fade
    return np.clip(a, 0, 255).astype(np.uint8)

@lru_cache(maxsize=1)
def bottom_fade_photo():
    y = np.arange(H); a = np.maximum(np.clip((y - 980) / 820, 0, 1) ** 1.2 * 0.8, np.clip(1 - y / 320, 0, 1) * 0.55)
    g = np.zeros((H, W, 4), np.uint8); g[..., :3] = DARKBG; g[..., 3] = (a[:, None] * 255).astype(np.uint8); return g

def draw_photo(fr, key, wd, t, t0, t1, credit, fy=0.3):
    img = photo_np(f'{wd}/assets/{key}.jpg', fy); u = (t - t0) / max(1, t1 - t0)
    s = 1.0 + 0.06 * u; mw, mh = img.shape[1], img.shape[0]
    M = np.float32([[1 / 1.08 * s, 0, 0], [0, 1 / 1.08 * s, 0]]); M[0, 2] = -(mw * M[0, 0] - W) / 2; M[1, 2] = -(mh * M[1, 1] - H) / 2
    cv2.warpAffine(img, M, (W, H), dst=fr, borderMode=cv2.BORDER_REFLECT)
    blend(fr, bottom_fade_photo(), 0, 0)
    blend(fr, archive_labels(credit), 0, 0)

@lru_cache(maxsize=8)
def archive_labels(credit):
    im = Image.new('RGBA', (W, TAB_Y + 110), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.text((44, TAB_Y + 64), 'ARCHIVE · 史料', font=F(22, 3), fill=(255, 255, 255, 190))
    c = ('PHOTO · ' + credit)[:60]; d.text((W - 44 - tl(c, F(20, 3)), TAB_Y + 66), c, font=F(20, 3), fill=(255, 255, 255, 170))
    return np.array(im)

@lru_cache(maxsize=1)
def dark_bg():
    y = np.linspace(0, 1, H)[:, None, None]; x = np.linspace(-1, 1, W)[None, :, None]
    v = 1 - 0.35 * (x ** 2) - 0.25 * y
    a = np.array(DARKBG, np.float32)[None, None, :] * (0.7 + 0.6 * v) + grain(W, H, 9) * 0.6
    return np.clip(a, 0, 255).astype(np.uint8)

@lru_cache(maxsize=32)
def full_gradients(dy=None):
    dy = DY if dy is None else dy
    g = np.zeros((H, W, 4), np.uint8); y = np.arange(H)
    top = np.clip(1 - (y - dy) / 380, 0, 1) ** 1.6; top[y < dy] = 1; top = np.maximum(top * 0.96, np.clip(1 - y / (TAB_Y + 90), 0, 1) * 0.6)
    bot = np.clip((y - 1300) / 620, 0, 1) ** 1.3 * 0.62
    a = np.maximum(top, bot); g[..., :3] = (12, 11, 10); g[..., 3] = (a[:, None] * 255).astype(np.uint8)
    return g

@lru_cache(maxsize=1)
def bottom_gradient():
    g = np.zeros((H, W, 4), np.uint8); y = np.arange(H); a = np.clip((y - 1250) / 670, 0, 1) * 0.9
    g[..., :3] = (12, 11, 10); g[..., 3] = (a[:, None] * 255).astype(np.uint8); return g

@lru_cache(maxsize=16)
def name_img(text):
    f = F(34, 6); w = int(tl(text, f)) + 44; im = Image.new('RGBA', (w + 8, 62), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.rounded_rectangle([4, 4, w + 4, 58], 12, fill=PAPER + (240,)); d.rectangle([4, 4, 12, 58], fill=RED + (255,))
    d.text((w / 2 + 8, 31), text, font=f, fill=INK + (255,), anchor='mm'); return np.array(im)

def draw_names(fr, doc, t, z, dyc):
    for g in doc.names:
        if not (g['t0'] <= t < g['t1']): continue
        a = min(1, (t - g['t0']) * 4, (g['t1'] - t) * 4)
        for k, (nm, x, y) in enumerate(g['tags']):
            M = speaker_full_affine(z, dyc); X = M[0, 0] * x + M[0, 2]; Y = M[1, 1] * y + M[1, 2]
            q = ease((t - g['t0'] - 0.15 * k) * 3); im = name_img(nm)
            blend(fr, im, X - im.shape[1] / 2, Y - im.shape[0] / 2 + 16 * (1 - q), a * q)

# =============================== tabs & subtitles ===============================
def draw_tabs(fr, doc, t):
    if not doc.tabs: return
    n = len(doc.tabs); x0, x1 = 44, W - 44; gap = 18; sw = (x1 - x0 - gap * (n - 1)) / n
    cur = max([i for i, tb in enumerate(doc.tabs) if tb['t'] <= t + 1e-6] or [0])
    im = tabs_img(tuple(tb['label'] for tb in doc.tabs), cur)
    blend(fr, im, 0, 0)
    t0 = doc.tabs[cur]['t']; t1 = doc.tabs[cur + 1]['t'] if cur + 1 < n else doc.T
    xs = x0 + cur * (sw + gap); fr[TAB_Y:TAB_Y + 4, int(xs):int(xs + sw * min(1, (t - t0) / max(1, t1 - t0)))] = YEL

@lru_cache(maxsize=8)
def tabs_img(labels, cur):
    n = len(labels); x0, x1 = 44, W - 44; gap = 18; sw = (x1 - x0 - gap * (n - 1)) / n
    im = Image.new('RGBA', (W, TAB_Y + 60), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    for i, lb in enumerate(labels):
        xs = x0 + i * (sw + gap)
        d.rectangle((xs, TAB_Y, xs + sw, TAB_Y + 3), fill=(255, 255, 255, 70))
        d.text((xs, TAB_Y + 14), lb, font=F(28, 6 if i == cur else 3), fill=(255, 255, 255, 235 if i == cur else 120))
    return np.array(im)

def sub_at(doc, t):
    for i, s in enumerate(doc.subs):
        if s['s'] <= t < s['e']: return i
    return None

_subc = {}
def sub_img(doc, i):
    if i in _subc: return _subc[i]
    text = doc.subs[i]['t']; size = 58
    while tl(text, F(size)) > 960 and size > 40: size -= 2
    f = F(size); segs = []; k = 0
    while k < len(text):
        for kw in doc.kw:
            if text.startswith(kw, k): segs.append((kw, True)); k += len(kw); break
        else:
            if segs and not segs[-1][1]: segs[-1] = (segs[-1][0] + text[k], False)
            else: segs.append((text[k], False))
            k += 1
    w = int(tl(text, f)) + 60; im = Image.new('RGBA', (w, size + 60), (0, 0, 0, 0)); d = ImageDraw.Draw(im); x = 30
    for sg, hi in segs:
        d.text((x, 24), sg, font=f, fill=(YEL if hi else WHITE) + (255,), stroke_width=2, stroke_fill=(0, 0, 0, 160)); x += tl(sg, f)
    sh = Image.new('RGBA', im.size, (0, 0, 0, 0)); sh.paste((0, 0, 0, 170), mask=im.split()[3])
    out = Image.new('RGBA', im.size, (0, 0, 0, 0)); out.alpha_composite(sh.filter(ImageFilter.GaussianBlur(7)), (0, 3)); out.alpha_composite(im)
    _subc.clear() if len(_subc) > 40 else None; _subc[i] = np.array(out); return _subc[i]

# =============================== frame composer ===============================
class Renderer:
    def __init__(s, doc):
        s.doc = doc; s.lut = grade_lut(doc.plan['grade']); s.cards = {}
        for g in doc.segs: pass
        s.zs = [1.0, 1.07, 1.03, 1.10]

    def beat_at(s, t):
        k = 0
        for i, b in enumerate(s.doc.beats):
            if b['t'] <= t + 1e-6: k = i
        return k

    def card(s, k):
        if k not in s.cards:
            if len(s.cards) > 4: s.cards.pop(next(iter(s.cards)))
            s.cards[k] = make_card(s.doc.beats[k])
        return s.cards[k]

    def pip_p(s, k, t):
        b = s.doc.beats[k]; cur = 1.0 if MODE[b['type']] == 'pip' else 0.0
        prev = (1.0 if MODE[s.doc.beats[k - 1]['type']] == 'pip' else 0.0) if k > 0 else cur
        return prev + (cur - prev) * min(1, (t - b['t']) * FPS / 12)

    def face_f(s, k, t):
        b = s.doc.beats[k]; cur = 1.0 if b['type'] == 'face' else 0.0
        prev = (1.0 if s.doc.beats[k - 1]['type'] == 'face' else 0.0) if k > 0 else cur
        return prev + (cur - prev) * eio((t - b['t']) * FPS / 15)

    def seg_of(s, fi):
        for i, g in enumerate(s.doc.segs):
            if fi < g['nf0'] + g['n']: return i, g
        return len(s.doc.segs) - 1, s.doc.segs[-1]

    def frame(s, src, fi):
        doc = s.doc; t = fi / FPS; k = s.beat_at(t); b = doc.beats[k]; p = s.pip_p(k, t)
        src = cv2.LUT(src, s.lut)
        if doc.mask: src = frost_band(src, *doc.mask)
        si, g = s.seg_of(fi); t0 = max(g['nf0'] / FPS, b['t'])        # slow push restarts at each jump cut AND each beat, capped:
        z = s.zs[(si + k) % 4] + min(0.05, 0.01 * (t - t0))             # an uncut long take would otherwise zoom without limit
        fa_ = s.face_f(k, t); dyc = DY * (1 - fa_); z += FACE_ZOOM * fa_
        fr = np.empty((H, W, 3), np.uint8)
        pb = b if b['type'] == 'photo' else (doc.beats[k - 1] if k > 0 and doc.beats[k - 1]['type'] == 'photo' and p > 0.001 else None)
        if p > 0.001 and pb is not None:
            cr = doc.credits.get(pb['image'], {})
            draw_photo(fr, pb['image'], doc.wd, t, pb['t'], pb['e'], (cr.get('artist') or '')[:30] + (' · ' + cr['license'] if cr.get('license') else ''), pb.get('focus', 0.3))
            fa = ease((t - b['t']) * FPS / 10) if pb is b else 1
            if fa < 1:                                   # cross-fade from the speaker frame, never from black
                base = np.full((H, W, 3), (12, 11, 10), np.uint8); draw_speaker(base, src, 0, z, dyc)
                fr[:] = (fr * fa + base * (1 - fa)).astype(np.uint8)
        elif p > 0.001:
            fr[:] = dark_bg()
        else:
            fr[:] = (12, 11, 10)
        draw_speaker(fr, src, p, z, dyc)
        if p < 0.5: blend(fr, full_gradients(int(dyc) // 10 * 10), 0, 0)
        if p < 0.5 and doc.names: draw_names(fr, doc, t, z, dyc)
        c = s.card(k)
        if c is not None:
            ci = card_frame(c, t); ent = ease((t - b['t']) * FPS / AN)
            img, r = ci, 0
            sh = s.shadow(k, ci.shape)
            blend(fr, sh, c['x'] - 18, c['y'] - 8 - int(40 * (1 - ent)), ent * 0.9)
            blend(fr, ci, c['x'], c['y'] - int(40 * (1 - ent)), ent)
            st = c.get('stamp')
            if st and t >= st['t']:
                sp = stamp_np(st['text']); q = (t - st['t']) * FPS / 7
                sc = 1 + 0.9 * (1 - ease(q)); im = cv2.resize(sp, (int(sp.shape[1] * sc), int(sp.shape[0] * sc))) if q < 1 else sp
                cx = c['x'] + ci.shape[1] - sp.shape[1] / 2 - 20; cy = c['y'] + 30
                blend(fr, im, cx - im.shape[1] / 2, cy - im.shape[0] / 2 + 20, min(1, q * 1.5))
        draw_tabs(fr, doc, t)
        si = sub_at(doc, t)
        if si is not None:
            im = sub_img(doc, si); q = ease((t - doc.subs[si]['s']) * FPS / 3)
            sy = doc.sub_y if p < 0.5 else 1415
            if doc.mask and p < 0.5:             # sit on the frosted bar, following the speaker zoom
                sy = int(FACE[1] + dyc + z * ((doc.mask[0] + doc.mask[1]) / 2 - FACE[1]) - im.shape[0] / 2 + 4)
            blend(fr, im, (W - im.shape[1]) // 2, sy + int(10 * (1 - q)), 0.35 + 0.65 * q)
        return fr

    _sh = {}
    def shadow(s, k, shape):
        key = (k, shape[:2])
        if key not in s._sh:
            h, w = shape[:2]; a = np.zeros((h + 40, w + 36, 4), np.uint8)
            a[20:20 + h, 18:18 + w, 3] = 150; a[..., 3] = cv2.GaussianBlur(a[..., 3], (0, 0), 10)
            s._sh.clear() if len(s._sh) > 6 else None; s._sh[key] = a
        return s._sh[key]

# =============================== drivers ===============================
def decode_from(src_path, sf):
    return subprocess.Popen(['ffmpeg', '-v', 'error', '-ss', f'{sf / FPS:.5f}', '-i', src_path, '-map', '0:v:0', '-vf', 'fps=30',
                             '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE, bufsize=W * H * 3 * 4)

def render_chunk(wd, ci, f0, f1):
    doc = Doc(wd); R = Renderer(doc); out = f'{wd}/render/chunk_{ci:02d}.mp4'
    srcidx = []
    for fi in range(f0, f1):
        _, g = R.seg_of(fi); srcidx.append(max(doc.cover, g['sf'] + fi - g['nf0']))
    dec = decode_from(doc.plan['src'], srcidx[0])
    enc = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                            '-c:v', 'h264_videotoolbox', '-b:v', '12M', '-pix_fmt', 'yuv420p', '-color_primaries', 'bt709',
                            '-color_trc', 'bt709', '-colorspace', 'bt709', out], stdin=subprocess.PIPE)
    cur = srcidx[0] - 1; frame = None
    for j, fi in enumerate(range(f0, f1)):
        while cur < srcidx[j]:
            buf = dec.stdout.read(W * H * 3)
            if len(buf) < W * H * 3: break
            frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3); cur += 1
        enc.stdin.write(R.frame(frame, fi).tobytes())
    enc.stdin.close(); enc.wait(); dec.kill()

def build_audio(wd):
    plan = json.load(open(f'{wd}/plan.json'))
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', plan['src'], '-map', '0:a:0', '-ac', '2', '-ar', '48000', '-f', 'f32le', '-'],
                         capture_output=True).stdout
    a = np.frombuffer(raw, np.float32).reshape(-1, 2)
    off = int(round(plan.get('audio_offset', 0) * 48000))       # audio starts later/earlier than video -> pad / trim
    a = np.vstack([np.zeros((off, 2), np.float32), a]) if off > 0 else a[-off:]
    fade = np.linspace(0, 1, 240)[:, None]; out = []
    for g in plan['segs']:
        st = g['sf'] * 1600; n = g['n'] * 1600; c = a[st:st + n].copy()        # 48000/30 = 1600 samples per frame
        if len(c) < n: c = np.vstack([c, np.zeros((n - len(c), 2), np.float32)])
        c[:240] *= fade; c[-240:] *= fade[::-1]; out.append(c)
    np.concatenate(out).tofile(f'{wd}/render/audio.f32')

def full_render(wd, out, jobs):
    os.makedirs(f'{wd}/render', exist_ok=True)
    for f in os.listdir(f'{wd}/render'): os.remove(f'{wd}/render/{f}')
    doc = Doc(wd); N = doc.NF; bounds = [round(N * i / jobs) for i in range(jobs + 1)]
    ps = [subprocess.Popen([sys.executable, __file__, wd, '--chunk', str(i), str(bounds[i]), str(bounds[i + 1])],
                           stdout=open(f'{wd}/render/log_{i}.txt', 'w'), stderr=subprocess.STDOUT) for i in range(jobs)]
    build_audio(wd)
    bad = [i for i, p in enumerate(ps) if p.wait() != 0]
    if bad: sys.exit(f'chunks failed: {bad} (see {wd}/render/log_*.txt)')
    with open(f'{wd}/render/list.txt', 'w') as fh:
        for i in range(jobs): fh.write(f"file '{wd}/render/chunk_{i:02d}.mp4'\n")
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', f'{wd}/render/list.txt', '-f', 'f32le', '-ar', '48000',
                    '-ac', '2', '-i', f'{wd}/render/audio.f32', '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
                    '-af', 'loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', out], check=True)
    print('wrote', out)

def stills(wd, times):
    doc = Doc(wd); R = Renderer(doc); os.makedirs(f'{wd}/preview', exist_ok=True); outs = []
    for tt in times:
        fi = int(tt * FPS); _, g = R.seg_of(fi); sfi = max(doc.cover, g['sf'] + fi - g['nf0'])
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{sfi / FPS:.4f}', '-i', doc.plan['src'], '-frames:v', '1', '-vf', 'fps=30',
                              '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
        fr = R.frame(np.frombuffer(raw[:W * H * 3], np.uint8).reshape(H, W, 3), fi)
        p = f'{wd}/preview/st_{tt:07.1f}.jpg'; Image.fromarray(fr).save(p, quality=88); outs.append(p)
    n = len(outs); cols = min(8, n); rows = (n + cols - 1) // cols
    sheet = Image.new('RGB', (cols * 300, rows * 533))
    for i, p in enumerate(outs): sheet.paste(Image.open(p).resize((300, 533)), ((i % cols) * 300, (i // cols) * 533))
    sheet.save(f'{wd}/preview/sheet.jpg', quality=85); print('sheet', f'{wd}/preview/sheet.jpg')

if __name__ == '__main__':
    wd = os.path.abspath(sys.argv[1]); args = sys.argv[2:]
    if args and args[0] == '--chunk': render_chunk(wd, int(args[1]), int(args[2]), int(args[3]))
    elif args and args[0] == '--still': stills(wd, [float(x) for x in args[1:]])
    elif args and args[0] == '--beats':   # print resolved beat times (for picking preview times)
        d = Doc(wd)
        for b in d.beats: print(f"{b['t']:7.1f}-{b['e']:7.1f} {b['type']:6s} {b.get('label') or b.get('title') or b.get('big') or ''}")
    else:
        out = args[args.index('--out') + 1] if '--out' in args else f'{wd}/explainer.mp4'
        jobs = int(args[args.index('--jobs') + 1]) if '--jobs' in args else 8
        full_render(wd, out, jobs)
