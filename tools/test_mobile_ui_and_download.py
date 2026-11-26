import asyncio
import json
import subprocess
import time
import urllib.request
from pathlib import Path
import websockets

ADB_BIN = r"C:\Users\ADMIN\AppData\Local\Android\Sdk\platform-tools\adb.exe"
DEVICE_ID = "10BEAP0R4Q00439"
EVIDENCE_DIR = Path("test_results/physical_device_evidence")
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

def adb_cmd(*args):
    cmd = [ADB_BIN, "-s", DEVICE_ID] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, check=True)

def take_device_screenshot(filename: str) -> str:
    remote_path = f"/sdcard/{filename}"
    local_path = EVIDENCE_DIR / filename
    subprocess.run([ADB_BIN, "-s", DEVICE_ID, "shell", "screencap", "-p", remote_path], check=True)
    subprocess.run([ADB_BIN, "-s", DEVICE_ID, "pull", remote_path, str(local_path)], check=True)
    print(f"  [SCREENSHOT] Saved: {local_path}")
    return str(local_path)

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

async def main():
    print("Connecting to physical device DevTools...")
    adb_cmd("forward", "tcp:9222", "localabstract:webview_devtools_remote_25218")
    time.sleep(1)

    pages_data = urllib.request.urlopen("http://127.0.0.1:9222/json/list").read().decode()
    pages = json.loads(pages_data)
    page = next(p for p in pages if p.get("type") == "page")
    ws_url = page["webSocketDebuggerUrl"]
    print(f"Connected to CDP page: {page.get('title')} ({ws_url})")

    async with websockets.connect(ws_url, max_size=20 * 1024 * 1024) as ws:
        # Reload page with ignoreCache
        print("Reloading page on phone to pick up deployed build v20261119_v14_mobile_download...")
        reload_msg = {
            "id": 9991,
            "method": "Page.reload",
            "params": {"ignoreCache": True}
        }
        await ws.send(json.dumps(reload_msg))
        await asyncio.sleep(4)

        # Wait for app to be initialized
        print("Waiting for window.app initialization...")
        for _ in range(15):
            is_ready = await evaluate_js(ws, "typeof window.app !== 'undefined' && window.app.state !== undefined")
            if is_ready:
                break
            await asyncio.sleep(1)

        # Login demo if needed
        print("Ensuring session active...")
        await evaluate_js(ws, """(async () => {
            if (!window.app.state.doctorName) {
                await window.app.loginDemo();
            }
            return window.app.state.doctorName;
        })()""", await_promise=True)
        await asyncio.sleep(2)

        # Navigate to Export / trigger export
        print("Triggering exportPaediatricExcel...")
        res = await evaluate_js(ws, """(async () => {
            const camp = window.app.state.camps && window.app.state.camps[0];
            const campId = camp ? camp.id : null;
            window.app.exportPaediatricExcel(campId);
            return 'triggered';
        })()""", await_promise=True)
        print("Export trigger result:", res)

        await asyncio.sleep(3)
        take_device_screenshot("mobile_excel_view_updated.png")

        # Check DOM element layout
        banner_info = await evaluate_js(ws, """(() => {
            const b = document.getElementById('excel-download-banner');
            const toast = document.getElementById('toast');
            const ribbon = document.querySelector('.excel-ribbon');
            return {
                banner_visible: b ? b.style.display : null,
                banner_text: b ? b.innerText : null,
                toast_class: toast ? toast.className : null,
                toast_text: toast ? toast.innerText : null,
                ribbon_title: document.getElementById('excel-ribbon-filename') ? document.getElementById('excel-ribbon-filename').innerText : null
            };
        })()""")
        print("Banner info on mobile screen:", json.dumps(banner_info, indent=2))

        # Check files in /sdcard/Download
        ls_res = subprocess.run([ADB_BIN, "-s", DEVICE_ID, "shell", "ls -la /sdcard/Download/"], capture_output=True, text=True)
        print("Files in /sdcard/Download/:\n", ls_res.stdout[-500:])

if __name__ == "__main__":
    asyncio.run(main())
