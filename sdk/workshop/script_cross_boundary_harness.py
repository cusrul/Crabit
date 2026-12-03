from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backend as backend_module
import opencode_local as runner
import workshop_mcp


def _dispatch(name, arguments):
    if name == "list_local_scripts":
        text = _BACKEND._list_local_scripts(arguments.get("client_id"))
    elif name == "read_local_script":
        text = _BACKEND._read_local_script(
            arguments.get("client_id"), arguments.get("script_id")
        )
    elif name == "save_local_script":
        text = _BACKEND._save_local_script(arguments)
    else:
        raise ValueError("unexpected tool in the cross-boundary harness")
    return [{"type": "text", "text": text}]


def _serve(draft):
    backend = backend_module.WorkshopBackend(
        draft=draft,
        host="192.168.1.20",
        port=0,
        code="123456",
        image="sha256:" + "1" * 64,
        session=None,
        session_factory=lambda: None,
        repo_root=Path(__file__).resolve().parents[2],
        lan_mode=True,
        lan_authoring=True,
        author_web=True,
        print_code=False,
    )
    backend.start()
    server = backend_module._Server(("127.0.0.1", 0), backend)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return backend, server, thread


def main():
    global _BACKEND
    with tempfile.TemporaryDirectory(prefix="crabit-script-boundary-") as temp:
        session = Path(temp) / "session"
        project = session / "project"
        app = project / runner.APP_REAL_RELATIVE
        app.mkdir(parents=True)
        (session / "stage.json").write_text("{}", encoding="utf-8")
        (app / "app_clock.h").write_text("// harness\n", encoding="utf-8")
        _BACKEND, server, thread = _serve(session)
        mcp = workshop_mcp.WorkshopMcp(
            _dispatch,
            tools=workshop_mcp.LAN_AUTHOR_TOOLS,
            allowed_tools=tuple(
                tool["name"] for tool in workshop_mcp.LAN_AUTHOR_TOOLS
            ),
            instructions=workshop_mcp.SHARED_AUTHOR_INSTRUCTIONS,
        )
        print(
            json.dumps(
                {
                    "ready": True,
                    "port": server.server_address[1],
                    "code": "123456",
                }
            ),
            flush=True,
        )
        try:
            for line in sys.stdin:
                if not line.strip():
                    continue
                request = json.loads(line)
                command = request.get("command")
                arguments = request.get("arguments") or {}
                response = mcp.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": request.get("id", 1),
                        "method": "tools/call",
                        "params": {"name": command, "arguments": arguments},
                    }
                )
                print(json.dumps(response), flush=True)
        finally:
            server.shutdown()
            server.server_close()
            _BACKEND.close()
            thread.join(timeout=5.0)
    return 0


_BACKEND = None

if __name__ == "__main__":
    raise SystemExit(main())
