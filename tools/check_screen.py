import asyncio, json, urllib.request, websockets
async def test():
    pages_data = urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        msg = {'id': 1, 'method': 'Runtime.evaluate', 'params': {'expression': "JSON.stringify({ screen: window.app.state.currentScreen, exportDisplay: document.getElementById('screen-export') ? document.getElementById('screen-export').style.display : null, bannerDisplay: document.getElementById('excel-download-banner') ? document.getElementById('excel-download-banner').style.display : null, bannerRect: document.getElementById('excel-download-banner') ? document.getElementById('excel-download-banner').getBoundingClientRect() : null })", 'returnByValue': True}}
        await ws.send(json.dumps(msg))
        res = json.loads(await ws.recv())
        print(res.get('result', {}).get('result', {}).get('value'))
asyncio.run(test())
