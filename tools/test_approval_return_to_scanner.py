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
        print("Reloading page on Vivo I2219 phone with deployed build v16...")
        await ws.send(json.dumps({'id': 100, 'method': 'Page.reload', 'params': {'ignoreCache': True}}))
        await asyncio.sleep(4)

        for _ in range(15):
            val = await evaluate_js(ws, "typeof window.app !== 'undefined'")
            if val:
                break
            await asyncio.sleep(1)

        doctor = await evaluate_js(ws, """(async () => {
            if (!window.app.state.doctorName) await window.app.loginDemo();
            return window.app.state.doctorName;
        })()""", await_promise=True)
        print("Doctor logged in:", doctor)

        # Set active camp
        camp_info = await evaluate_js(ws, """(() => {
            const camp = window.app.state.camps && window.app.state.camps[0];
            if (camp) {
                window.app.state.selectedCampId = camp.id;
                return { id: camp.id, name: camp.name };
            }
            return null;
        })()""")
        print("Active camp set to:", camp_info)

        # Mock api calls to succeed so we test the workflow transition cleanly
        await evaluate_js(ws, f"""(() => {{
            window.app.api.reviewRecord = async () => ({{ success: true }});
            window.app.api.approveRecord = async () => ({{ success: true }});
            window.app.state.activeRecord = {{
                id: 'rec_test_123',
                camp_id: '{camp_info["id"] if camp_info else "camp_default"}',
                person_name: 'Test Student',
                age: '10',
                gender: 'M',
                height: '135',
                weight: '32',
                blood_pressure: '105/68',
                status: 'pending'
            }};
            window.app.go('review');
        }})()""")
        await asyncio.sleep(1)

        screen_before = await evaluate_js(ws, "window.app.state.currentScreen")
        print("Screen before approval:", screen_before)

        # Trigger bill and approval
        print("Executing approval & bill...")
        await evaluate_js(ws, "window.app.executeBillAndProceedToExcel()", await_promise=True)
        await asyncio.sleep(2)

        # Check screen after approval: should be 'scan'
        screen_after = await evaluate_js(ws, "window.app.state.currentScreen")
        print("Screen after approval:", screen_after)
        assert screen_after == "scan", f"Expected 'scan', got {screen_after}"

        # Check toast message
        toast_text = await evaluate_js(ws, "document.getElementById('toast') ? document.getElementById('toast').innerText : ''")
        print("Toast feedback:", toast_text)

        # Check scan step UI
        step_title = await evaluate_js(ws, "document.getElementById('stl') ? document.getElementById('stl').innerText : ''")
        print("Scanner step title:", step_title)

        print("\nSUCCESS: After approval, user is automatically brought directly back to the camp scanner page!")

asyncio.run(test())
