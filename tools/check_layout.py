import asyncio
import json
import urllib.request
import websockets

async def check_layout():
    pages_data = urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        js = """(() => {
            function getBox(el) {
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height), text: el.innerText ? el.innerText.slice(0, 40) : '' };
            }
            return {
                viewport: { width: window.innerWidth, height: window.innerHeight },
                banner: getBox(document.getElementById('excel-download-banner')),
                ribbon: getBox(document.querySelector('.excel-ribbon')),
                grid: getBox(document.getElementById('excel-grid-container')),
                toast: getBox(document.getElementById('toast')),
                exportCards: getBox(document.querySelector('.export-cards') || document.querySelector('#screen-export .card'))
            };
        })()"""
        msg = {'id': 1, 'method': 'Runtime.evaluate', 'params': {'expression': js, 'returnByValue': True}}
        await ws.send(json.dumps(msg))
        res = json.loads(await ws.recv())
        print(json.dumps(res.get('result', {}).get('result', {}).get('value'), indent=2))

asyncio.run(check_layout())
