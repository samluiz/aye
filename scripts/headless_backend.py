import asyncio
import json
from pathlib import Path

from vox2ai.config import AppConfig
from vox2ai.desktop_server import DesktopServer

file = Path("/tmp/.local/share/gnome-shell/extensions/vox2ai@samluiz.com/extension.js")
if Path.home() != Path("/tmp") or not Path("/tmp/rt").is_dir():
    raise SystemExit("Run scripts/test_headless_gnome.sh in the repository.")
file.write_text(
    ("import GLib from 'gi://GLib';\n" + file.read_text()).replace(
        "this._controller.startBackend();",
        """
            let sent = false;
            this._controller.onUpdate(s => {
                if (s.config && !sent) {
                    sent = true;
                    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1900, () => {
                        this._indicator.menu.open();
                        log("SMOKE submitted " + this._controller.submitPrompt("Test UI"));
                        return false;
                    });
                }
                const last=s.messages.at(-1);
                if (last?.streaming && last.text==="Hello")
                    log("SMOKE delta");
                if (last?.role==="assistant" && !last.streaming && last.text==="Hello **GNOME**")
                    log("SMOKE complete");
            });
            this._controller.startBackend();""",
    )
)


async def handle(reader, writer):
    headers = await reader.readuntil(b"\r\n\r\n")
    size = int(headers.lower().split(b"content-length: ")[1].split(b"\r")[0])
    data = json.loads(await reader.readexactly(size))
    assert len(data["tools"]) == 5
    writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: text/event-stream\r\n\r\n")
    for chunk in ["Hello", " **GNOME**"]:
        event = {
            "id": "abc",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "fake",
            "choices": [{"index": 0, "delta": {"content": chunk}}],
        }
        writer.write(("data: " + json.dumps(event) + "\n\n").encode())
        await writer.drain()
        await asyncio.sleep(0.2)
    writer.write(b"data: [DONE]\n\n")
    await writer.drain()
    writer.close()


async def main():
    async with await asyncio.start_server(handle, "127.0.0.1", 8787):
        await serve()


async def serve():
    cfg = AppConfig()
    cfg.llm.base_url = "http://127.0.0.1:8787/v1"
    cfg.llm.api_key = "dummy"
    server = DesktopServer(cfg)
    await server.start()
    print("SANDBOX READY", flush=True)
    await asyncio.Future()


asyncio.run(main())
