import json
import os
import socket
from typing import Any

socket_base = f"{os.getenv('XDG_RUNTIME_DIR')}/hypr/{os.getenv('HYPRLAND_INSTANCE_SIGNATURE')}"
socket_path = f"{socket_base}/.socket.sock"
socket2_path = f"{socket_base}/.socket2.sock"
_DEFAULT_SOCKET_PATH = socket_path
_DEFAULT_SOCKET2_PATH = socket2_path

_lua_config_cache: bool | None = None


class HyprlandIPCError(RuntimeError):
    """Raised when the Hyprland IPC socket is unavailable or communication fails."""


def get_socket_path(socket_name: str = ".socket.sock") -> str:
    runtime_dir = os.getenv("XDG_RUNTIME_DIR")
    signature = os.getenv("HYPRLAND_INSTANCE_SIGNATURE")
    if not runtime_dir or not signature:
        raise HyprlandIPCError(
            "Hyprland session not detected (XDG_RUNTIME_DIR or HYPRLAND_INSTANCE_SIGNATURE is not set)"
        )
    return f"{runtime_dir}/hypr/{signature}/{socket_name}"


def get_focused_monitor(monitors: Any) -> dict[str, Any] | None:
    if not isinstance(monitors, list):
        return None
    return next((monitor for monitor in monitors if isinstance(monitor, dict) and monitor.get("focused")), None)


def message(msg: str, is_json: bool = True) -> str | dict[str, Any]:
    path = socket_path if socket_path != _DEFAULT_SOCKET_PATH else get_socket_path(".socket.sock")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(path)

            if is_json:
                msg = f"j/{msg}"
            sock.sendall(msg.encode())

            chunks = []
            while True:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                chunks.append(chunk)
            resp = b"".join(chunks).decode()
    except OSError as exc:
        raise HyprlandIPCError(f"failed to communicate with Hyprland IPC socket ({path}): {exc}") from exc

    return json.loads(resp) if is_json else resp


def is_lua_config() -> bool:
    global _lua_config_cache
    if _lua_config_cache is not None:
        return _lua_config_cache
    try:
        result = message("status")
        if isinstance(result, dict):
            _lua_config_cache = bool(result["configProvider"] == "lua")
        else:
            _lua_config_cache = False
        return _lua_config_cache
    except Exception:
        _lua_config_cache = False
        return False


DISPATCHER_MAP_LUA = {
    "togglespecialworkspace": lambda *a: (
        f'hl.dsp.workspace.toggle_special("{a[0]}")' if a else "hl.dsp.workspace.toggle_special()"
    ),
    "movetoworkspacesilent": lambda *a: (
        f'hl.dsp.window.move({{window = "address:{a[0].split(",")[1].replace("address:", "")}", workspace = "{a[0].split(",")[0]}", follow = false}})'
    ),
    "exec": lambda *a: 'hl.dsp.exec_cmd("' + " ".join(a).replace("\\", "\\\\").replace('"', '\\"') + '")',
}


def dispatch(dispatcher: str, *args: str) -> bool:
    if is_lua_config() and dispatcher in DISPATCHER_MAP_LUA:
        lua_dispatch = DISPATCHER_MAP_LUA[dispatcher](*args)
        return message(f"dispatch {lua_dispatch}", is_json=False) == "ok"
    return message(f"dispatch {dispatcher} {' '.join(map(str, args))}".rstrip(), is_json=False) == "ok"


def batch(*msgs: str, is_json: bool = False) -> str | dict[str, Any]:
    formatted_msgs = msgs

    if is_json:
        formatted_msgs = [f"j/{m.strip()}" for m in msgs]

    return message(f"[[BATCH]]{';'.join(formatted_msgs)}", is_json=False)
