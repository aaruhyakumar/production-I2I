import asyncio, json, urllib.request, websockets, subprocess
ADB_BIN = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
DEVICE_ID = "10BEAP0R4Q00439"

async def test():
    pages_data = urllib.request.urlopen('http://127.0.0.1:9222/json/list').read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get('type') == 'page')
    async with websockets.connect(page['webSocketDebuggerUrl']) as ws:
        msg = {'id': 1, 'method': 'Runtime.evaluate', 'params': {'expression': "window.app.go('export')", 'returnByValue': True}}
        await ws.send(json.dumps(msg))
        print(await ws.recv())
        await asyncio.sleep(2)
        subprocess.run([ADB_BIN, "-s", DEVICE_ID, "shell", "screencap", "-p", "/sdcard/export_screen_live.png"])
        subprocess.run([ADB_BIN, "-s", DEVICE_ID, "pull", "/sdcard/export_screen_live.png", "test_results/physical_device_evidence/export_screen_live.png"])
        print("Saved export_screen_live.png")
asyncio.run(test())
