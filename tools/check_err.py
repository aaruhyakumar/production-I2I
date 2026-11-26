import asyncio
import json
import urllib.request
import websockets

async def check_err():
    pages = json.loads(urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode())
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        msg = {'id': 1, 'method': 'Runtime.evaluate', 'params': {'expression': """(async () => {
            try {
                await window.app.executeBillAndProceedToExcel();
                return 'ok';
            } catch (e) {
                return 'Error: ' + e.message + ' | ' + e.stack;
            }
        })()""", 'awaitPromise': True, 'returnByValue': True}}
        await ws.send(json.dumps(msg))
        print(await ws.recv())

asyncio.run(check_err())
