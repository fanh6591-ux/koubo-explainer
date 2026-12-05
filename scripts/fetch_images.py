#!/usr/bin/env python3
"""Step 3: download the archive photos a beats.json asks for, from Wikimedia Commons (licensed, attributable).

Usage: fetch_images.py <workdir> [--list]   (reads <workdir>/beats.json -> "assets")

beats.json:
  "assets": {
     "camus":  {"file": "File:Albert Camus, gagnant de prix Nobel, portrait en buste, posé au bureau, faisant face à gauche, cigarette de tabagisme.jpg"},
     "island": {"query": "small island aerial ocean", "pick": 0}
  }
Writes <workdir>/assets/<key>.jpg and assets/credits.json ({key: {title, artist, license, url}}).
--list prints the top candidates for every query so you can choose "pick" (or a exact "file").
Downloads are image-only and decoded with Pillow; nothing is executed.
"""
import json, os, re, sys, html, io, time
import requests
from PIL import Image

API = 'https://commons.wikimedia.org/w/api.php'
UA = {'User-Agent': 'koubo-explainer/1.0 (video editing script)'}
s = requests.Session(); s.headers.update(UA)

def strip(x): return html.unescape(re.sub('<[^>]+>', '', x or '')).strip()

def candidates(query, n=8):
    r = s.get(API, params={'action': 'query', 'format': 'json', 'generator': 'search', 'gsrnamespace': 6, 'gsrsearch': f'{query} filetype:bitmap',
                           'gsrlimit': n, 'prop': 'imageinfo', 'iiprop': 'url|size|extmetadata', 'iiurlwidth': 1600}, timeout=30).json()
    pages = sorted(r.get('query', {}).get('pages', {}).values(), key=lambda p: p.get('index', 0))
    return [p for p in pages if p.get('imageinfo') and p['imageinfo'][0]['width'] >= 700]

def by_title(title):
    r = s.get(API, params={'action': 'query', 'format': 'json', 'titles': title, 'prop': 'imageinfo',
                           'iiprop': 'url|size|extmetadata', 'iiurlwidth': 1600}, timeout=30).json()
    return [p for p in r['query']['pages'].values() if p.get('imageinfo')]

def credit(p):
    ii = p['imageinfo'][0]; md = ii.get('extmetadata', {})
    return {'title': p['title'], 'artist': strip(md.get('Artist', {}).get('value'))[:80],
            'license': strip(md.get('LicenseShortName', {}).get('value')), 'url': ii.get('descriptionurl')}

def main(wd, list_only=False):
    beats = json.load(open(f'{wd}/beats.json'))
    os.makedirs(f'{wd}/assets', exist_ok=True)
    cpath = f'{wd}/assets/credits.json'
    credits = json.load(open(cpath)) if os.path.exists(cpath) else {}
    for key, spec in beats.get('assets', {}).items():
        out = f'{wd}/assets/{key}.jpg'
        if list_only:
            if 'query' in spec:
                print(f'## {key}: {spec["query"]}')
                for i, p in enumerate(candidates(spec['query'])):
                    ii = p['imageinfo'][0]; print(f'  [{i}] {p["title"]}  {ii["width"]}x{ii["height"]}  {credit(p)["license"]}')
            continue
        if os.path.exists(out): continue
        pages = by_title(spec['file']) if 'file' in spec else candidates(spec['query'])
        if not pages: print(f'!! {key}: nothing found'); continue
        p = pages[min(spec.get('pick', 0), len(pages) - 1)]
        url = p['imageinfo'][0].get('thumburl') or p['imageinfo'][0]['url']
        img = None
        for attempt in range(4):                       # upload.wikimedia.org rate-limits bursts (429 / HTML)
            r = s.get(url, timeout=60)
            if r.ok and r.headers.get('content-type', '').startswith('image/'):
                img = Image.open(io.BytesIO(r.content)).convert('RGB'); break
            time.sleep(3 * (attempt + 1))
        if img is None: print(f'!! {key}: download failed ({r.status_code})'); continue
        img.save(out, quality=92)
        credits[key] = credit(p); print(f'ok {key}: {p["title"]}  ({credits[key]["license"]})')
        json.dump(credits, open(cpath, 'w'), ensure_ascii=False, indent=1)
        time.sleep(1)

if __name__ == '__main__':
    main(os.path.abspath(sys.argv[1]), '--list' in sys.argv)
