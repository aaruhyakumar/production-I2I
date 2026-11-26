import asyncio
import json
import urllib.request
import websockets

async def test():
    pages_data = urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        msg = {
            'id': 1,
            'method': 'Runtime.evaluate',
            'params': {
                'expression': "document.querySelector('#excel-download-banner a') ? document.querySelector('#excel-download-banner a').href : 'none'",
                'returnByValue': True
            }
        }
        await ws.send(json.dumps(msg))
        res = json.loads(await ws.recv())
        url = res.get('result', {}).get('result', {}).get('value')
        print('Testing URL fetch:', url[:60], '...')
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req) as r:
            print('Status:', r.status)
            print('Content-Type:', r.headers.get('Content-Type'))
            print('Content-Disposition:', r.headers.get('Content-Disposition'))
            data = r.read()
            print('Successfully fetched', len(data), 'bytes of .xlsx!')

asyncio.run(test())
