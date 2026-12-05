#!/usr/bin/env python3
"""Transcribe an audio file with the local 讯飞听见 MCP server (SSE) and write word-level JSON.

Usage: transcribe_iflyrec.py <audio.mp3> <out_words.json>

Reads the server URL and X-API-Key from ~/.claude.json -> mcpServers.iflyrec at runtime (never copies the key).
Output: [{"t": "词", "s": start_sec, "e": end_sec}, ...]
Fallback if the server is unreachable: transcribe_whisper.py (mlx-whisper).
"""
import json, os, sys, threading, queue
import requests

cfg = json.load(open(os.path.expanduser('~/.claude.json')))['mcpServers']['iflyrec']
H = dict(cfg.get('headers', {}))
SSE_URL = cfg['url']
BASE = SSE_URL.rsplit('/', 1)[0]
sess = requests.Session(); sess.trust_env = False   # local server: never go through system proxy
q = queue.Queue()

def reader():
    r = sess.get(SSE_URL, headers={**H, 'Accept': 'text/event-stream'}, stream=True, timeout=None)
    buf = ''; ev = None
    for c in r.iter_content(chunk_size=None):           # iter_lines() buffers and hangs on SSE
        buf += c.decode('utf-8', 'replace')
        while '\n' in buf:
            line, buf = buf.split('\n', 1); line = line.rstrip('\r')
            if line.startswith('event:'): ev = line[6:].strip()
            elif line.startswith('data:'): q.put((ev, line[5:].strip()))

threading.Thread(target=reader, daemon=True).start()
_, ep = q.get(timeout=15)
POST = ep if ep.startswith('http') else BASE + ep
_id = [0]
def rpc(method, params=None, notify=False, timeout=1800):
    msg = {'jsonrpc': '2.0', 'method': method}
    if params is not None: msg['params'] = params
    if not notify: _id[0] += 1; msg['id'] = _id[0]
    sess.post(POST, json=msg, headers=H, timeout=30)
    if notify: return
    while True:
        _, d = q.get(timeout=timeout)
        try: j = json.loads(d)
        except ValueError: continue
        if j.get('id') == msg['id']: return j

def main(audio, out):
    rpc('initialize', {'protocolVersion': '2024-11-05', 'capabilities': {}, 'clientInfo': {'name': 'koubo-explainer', 'version': '1'}})
    rpc('notifications/initialized', notify=True)
    res = rpc('tools/call', {'name': 'transcribe_audio',
                             'arguments': {'filePath': os.path.abspath(audio), 'outputType': [1], 'transcriptLanguage': 'CN'}})
    d = json.loads(res['result']['content'][0]['text'])
    if not d.get('success'): sys.exit('iflyrec failed: ' + d.get('message', ''))
    tr = d['data']['transcriptResults']['results']['JSON']['data']['transcriptResult']
    words = [{'t': w['text'], 's': w['time'][0] / 1000, 'e': w['time'][1] / 1000}
             for p in tr['ps'] for w in p['words'] if w['text'].strip()]
    json.dump(words, open(out, 'w'), ensure_ascii=False)
    print(f'{len(words)} words -> {out}')

if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
