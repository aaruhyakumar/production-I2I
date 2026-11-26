import asyncio
import json
import time
import urllib.request
import websockets

async def evaluate_js(ws, expression: str, await_promise: bool = False):
    msg = {
        "id": int(time.time() * 1000) % 1000000,
        "method": "Runtime.evaluate",
        "params": {
            "expression": expression,
            "awaitPromise": await_promise,
            "returnByValue": True
        }
    }
    await ws.send(json.dumps(msg))
    while True:
        resp = json.loads(await ws.recv())
        if resp.get("id") == msg["id"]:
            if "exceptionDetails" in resp.get("result", {}):
                raise RuntimeError(f"JS Exception: {resp['result']['exceptionDetails']}")
            return resp.get("result", {}).get("result", {}).get("value")

async def test():
    pages_data = urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        # Check app ready
        for _ in range(15):
            val = await evaluate_js(ws, "typeof window.app !== 'undefined'")
            if val:
                break
            await asyncio.sleep(1)

        # Ensure login
        doctor = await evaluate_js(ws, """(async () => {
            if (!window.app.state.doctorName) await window.app.loginDemo();
            return window.app.state.doctorName;
        })()""", await_promise=True)
        print("Doctor logged in:", doctor)

        # Open Paediatric Excel
        print("\n1. Navigating to Paediatric Excel screen...")
        await evaluate_js(ws, "window.app.exportPaediatricExcel()")
        await asyncio.sleep(2)

        # Check screen
        scr = await evaluate_js(ws, "window.app.state.currentScreen")
        print("Current screen:", scr)

        # Verify NO toast is shown (because NO download was triggered!)
        toast_status = await evaluate_js(ws, "document.getElementById('toast') ? { text: document.getElementById('toast').innerText, on: document.getElementById('toast').classList.contains('on') } : null")
        print("Toast on opening screen:", toast_status)

        # Check banner button
        btn_text = await evaluate_js(ws, "document.querySelector('#excel-download-banner button') ? document.querySelector('#excel-download-banner button').innerText : null")
        print("Banner button text:", btn_text)

        # Now test MANUAL download click
        print("\n2. User explicitly clicks 'Download Excel' button...")
        await evaluate_js(ws, "window.app.executeExport()")
        await asyncio.sleep(1)

        # Check toast: now it shows download feedback!
        toast_after = await evaluate_js(ws, "document.getElementById('toast') ? { text: document.getElementById('toast').innerText, on: document.getElementById('toast').classList.contains('on') } : null")
        print("Toast after manual download click:", toast_after)

asyncio.run(test())
