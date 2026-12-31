"""Local Web UI and CLI controller for the wired AULA F75 (258A:010C).

Usage:
    python server.py                           # Start web panel at http://127.0.0.1:8750
    python server.py --no-browser --port 8750  # Start without auto-opening browser
    python server.py status                    # Read device state and save initial backup
    python server.py off                       # Turn off lights
    python server.py solid #00ccff --brightness 9
    python server.py effect 18 --brightness 9 --speed 3 --colorful
    python server.py preset cyber_neon
    python server.py side 3                    # 0=off, 1=fill, 2=breathing, 3=static
    python server.py sleep 300                 # seconds (0 disables)
    python server.py restore                   # Restore initial backup byte-for-byte
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
import os
import random
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from hid_f75 import (  # noqa: E402
    AulaF75Controller,
    ProtocolError,
    WinHidTransport,
    parse_hex_color,
)
from keymap import (  # noqa: E402
    EFFECTS,
    SIDE_LIGHT_MODES,
    SLEEP_OPTIONS,
    THEME_DEFS,
    build_layout,
    get_theme_colors,
)

INDEX_HTML = SCRIPT_DIR / "index.html"

STREAM_MODES: list[dict[str, str]] = [
    {"id": "rainbow_wave", "name_zh": "丝滑彩虹波浪", "desc": "全键横流光谱渐变（18 FPS）"},
    {"id": "aurora", "name_zh": "极光流动", "desc": "青绿与蓝紫交织的呼吸光带"},
    {"id": "cyber_pulse", "name_zh": "赛博脉冲", "desc": "电光蓝与洋红的双向波纹"},
    {"id": "starlight", "name_zh": "随机星芒", "desc": "夜空星光随机点亮并渐隐"},
]


def _hsv_rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (int(r * 255), int(g * 255), int(b * 255))


class StreamAnimator:
    """Runs volatile real-time animations over command 0x08 at 18 FPS (~55ms gap)."""

    def __init__(self, controller: AulaF75Controller, hid_lock: threading.Lock) -> None:
        self._ctrl = controller
        self._lock = hid_lock
        self._layout = build_layout()
        self._keys = self._layout["keys"]
        self._max_x = max(k["x"] + k["w"] / 2 for k in self._keys)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self.mode: str | None = None
        self.speed: float = 1.0
        self.brightness: float = 0.85
        self.running: bool = False
        self.last_error: str | None = None

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "running": self.running,
                "mode": self.mode,
                "speed": self.speed,
                "brightness": self.brightness,
                "last_error": self.last_error,
            }

    def start(self, mode: str, speed: float = 1.0, brightness: float = 0.85) -> dict[str, Any]:
        valid = {m["id"] for m in STREAM_MODES}
        if mode not in valid:
            raise ValueError(f"Unsupported stream mode: {mode!r}")
        self.stop()
        with self._state_lock:
            self.mode = mode
            self.speed = max(0.2, min(3.0, float(speed)))
            self.brightness = max(0.1, min(1.0, float(brightness)))
            self.last_error = None
            self.running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, args=(mode,), daemon=True)
        self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        with self._state_lock:
            self.running = False
            self.mode = None
        return self.status()

    def _run(self, mode: str) -> None:
        transport = self._ctrl.transport
        opened = False
        stars: dict[int, tuple[float, float]] = {}  # led -> (hue, life)
        t0 = time.monotonic()
        try:
            with self._lock:
                if isinstance(transport, WinHidTransport):
                    transport.open_persistent()
                    opened = True
                self._ctrl.enter_stream_mode()
                self._ctrl.set_stream_fps(18)

            while not self._stop_event.is_set():
                with self._state_lock:
                    spd = self.speed
                    bri = self.brightness
                t = (time.monotonic() - t0) * spd
                frame: dict[int, tuple[int, int, int]] = {}

                if mode == "rainbow_wave":
                    for k in self._keys:
                        nx = (k["x"] + k["w"] / 2) / self._max_x
                        hue = (nx * 0.9 - t * 0.28) % 1.0
                        frame[k["led"]] = _hsv_rgb(hue, 0.95, bri)
                elif mode == "aurora":
                    for k in self._keys:
                        nx = (k["x"] + k["w"] / 2) / self._max_x
                        ny = k["row"] / 5.0
                        wave = 0.5 + 0.5 * math.sin(nx * 5.0 - t * 1.4 + ny * 2.2)
                        hue = 0.42 + 0.30 * wave  # cyan-green to indigo-purple
                        val = bri * (0.45 + 0.55 * wave)
                        frame[k["led"]] = _hsv_rgb(hue, 0.85, val)
                elif mode == "cyber_pulse":
                    for k in self._keys:
                        nx = (k["x"] + k["w"] / 2) / self._max_x - 0.5
                        ny = (k["row"] / 5.0) - 0.5
                        dist = math.hypot(nx * 1.4, ny)
                        pulse = 0.5 + 0.5 * math.sin(dist * 9.0 - t * 3.0)
                        hue = 0.52 if pulse > 0.5 else 0.86
                        sat = 0.95
                        val = bri * (0.25 + 0.75 * pulse)
                        frame[k["led"]] = _hsv_rgb(hue, sat, val)
                elif mode == "starlight":
                    if random.random() < 0.45 * spd:
                        pick = random.choice(self._keys)["led"]
                        stars[pick] = (random.choice([0.52, 0.58, 0.78, 0.10, 0.92]), 1.0)
                    expired: list[int] = []
                    for led, (hue, life) in list(stars.items()):
                        life -= 0.045 * spd
                        if life <= 0:
                            expired.append(led)
                        else:
                            stars[led] = (hue, life)
                            frame[led] = _hsv_rgb(hue, 0.7, bri * life)
                    for led in expired:
                        stars.pop(led, None)
                    for k in self._keys:
                        frame.setdefault(k["led"], (0, 0, int(18 * bri)))

                with self._lock:
                    if self._stop_event.is_set():
                        break
                    self._ctrl.stream_frame(frame)
        except Exception as exc:
            with self._state_lock:
                self.last_error = str(exc)
                self.running = False
                self.mode = None
        finally:
            if opened and isinstance(transport, WinHidTransport):
                with self._lock:
                    transport.close()


class AppContext:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.controller = AulaF75Controller()
        self.animator = StreamAnimator(self.controller, self.lock)


def build_handler(ctx: AppContext):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, payload: Any, status: int = 200) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                html = INDEX_HTML.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html)
                return

            if path == "/api/meta":
                self._send_json({
                    "effects": EFFECTS,
                    "side_light_modes": SIDE_LIGHT_MODES,
                    "sleep_options": SLEEP_OPTIONS,
                    "layout": build_layout(),
                    "themes": [
                        {
                            "id": tid,
                            "name_zh": info["name_zh"],
                            "colors": {
                                str(led): f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
                                for led, rgb in info["colors"].items()
                            },
                        }
                        for tid, info in THEME_DEFS.items()
                    ],
                    "stream_modes": STREAM_MODES,
                })
                return

            if path == "/api/status":
                try:
                    with ctx.lock:
                        status = ctx.controller.read_status()
                    status["stream"] = ctx.animator.status()
                    self._send_json(status)
                except Exception as exc:
                    self._send_json({"connected": False, "error": str(exc)}, status=500)
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                body = self._read_json()

                if path == "/api/stream":
                    action = body.get("action", "start")
                    if action == "stop":
                        st = ctx.animator.stop()
                        self._send_json({"ok": True, "stream": st})
                        return
                    st = ctx.animator.start(
                        mode=str(body.get("mode", "rainbow_wave")),
                        speed=float(body.get("speed", 1.0)),
                        brightness=float(body.get("brightness", 0.85)),
                    )
                    self._send_json({"ok": True, "stream": st})
                    return

                # Any persistent write stops live streaming first
                ctx.animator.stop()

                if path == "/api/lighting":
                    effect = int(body["effect"])
                    brightness = int(body["brightness"]) if body.get("brightness") is not None else None
                    speed = int(body["speed"]) if body.get("speed") is not None else None
                    colorful = bool(body["colorful"]) if body.get("colorful") is not None else None
                    color_rgb = parse_hex_color(body["color"]) if body.get("color") else None
                    with ctx.lock:
                        res = ctx.controller.set_lighting(
                            effect=effect,
                            brightness=brightness,
                            speed=speed,
                            colorful=colorful,
                            color_rgb=color_rgb,
                        )
                    self._send_json({"ok": True, "status": res})
                    return

                if path == "/api/per-key":
                    raw_colors = body.get("colors", {})
                    rgb_map = {
                        int(k): parse_hex_color(v) for k, v in raw_colors.items()
                    }
                    with ctx.lock:
                        res = ctx.controller.set_per_key(rgb_map, activate=bool(body.get("activate", True)))
                    self._send_json({"ok": True, "status": res})
                    return

                if path == "/api/preset":
                    preset_id = str(body["preset"])
                    rgb_map = get_theme_colors(preset_id)
                    with ctx.lock:
                        res = ctx.controller.set_per_key(rgb_map, activate=True)
                    self._send_json({"ok": True, "status": res})
                    return

                if path == "/api/side-light":
                    mode = int(body["mode"])
                    with ctx.lock:
                        res = ctx.controller.set_side_light(mode)
                    self._send_json({"ok": True, "status": res})
                    return

                if path == "/api/sleep":
                    seconds = int(body["seconds"])
                    with ctx.lock:
                        res = ctx.controller.set_sleep_seconds(seconds)
                    self._send_json({"ok": True, "status": res})
                    return

                if path == "/api/restore":
                    with ctx.lock:
                        res = ctx.controller.restore_backup()
                    self._send_json({"ok": True, "status": res})
                    return

                self._send_json({"error": "Not found"}, status=404)
            except (KeyError, ValueError, ProtocolError, json.JSONDecodeError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)

    return Handler


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def _open_browser(url: str) -> None:
    if sys.platform == "win32":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return
        except OSError:
            pass
    webbrowser.open(url)


def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="狼蛛 AULA F75（有线 258A:010C）本地灯光控制器")
    parser.add_argument("--port", type=int, default=8750, help="Web UI 端口（默认 8750）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--no-browser", action="store_true", help="启动 Web UI 时不自动打开浏览器")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("status", help="读取当前键盘灯光状态（首次运行自动保存备份）")
    sub.add_parser("off", help="关闭键盘背光")
    sub.add_parser("restore", help="从 backup_initial.json 恢复初始配置")

    p_solid = sub.add_parser("solid", help="设置常亮纯色灯光")
    p_solid.add_argument("color", help="十六进制颜色，例如 #00ccff")
    p_solid.add_argument("--brightness", type=int, default=9, help="亮度 0..9")

    p_eff = sub.add_parser("effect", help="切换内置灯效 (0, 1..18, 21)")
    p_eff.add_argument("id", type=int, help="灯效编号")
    p_eff.add_argument("--brightness", type=int, default=None, help="亮度 0..9")
    p_eff.add_argument("--speed", type=int, default=None, help="速度 0..4")
    p_eff.add_argument("--color", default=None, help="单色颜色，例如 #ff6600")
    p_eff.add_argument("--colorful", action="store_true", help="使用七彩模式")

    p_preset = sub.add_parser("preset", help="应用预设单键主题")
    p_preset.add_argument("name", choices=list(THEME_DEFS.keys()), help="主题名称")

    p_side = sub.add_parser("side", help="设置侧灯条模式 (0=关闭 1=流光 2=呼吸 3=常亮)")
    p_side.add_argument("mode", type=int, choices=[0, 1, 2, 3])

    p_sleep = sub.add_parser("sleep", help="设置无线休眠时间（秒，0 为永不休眠）")
    p_sleep.add_argument("seconds", type=int, choices=SLEEP_OPTIONS)

    args = parser.parse_args(argv)
    ctrl = AulaF75Controller()

    if args.cmd == "status":
        ctrl.ensure_backup()
        status = ctrl.read_status()
        # Omit large per_key map in console summary for readability
        summary = {k: v for k, v in status.items() if k != "per_key"}
        summary["per_key_count"] = len(status.get("per_key", {}))
        _print_json(summary)
        return 0

    if args.cmd == "off":
        _print_json(ctrl.set_lighting(effect=0))
        return 0

    if args.cmd == "solid":
        rgb = parse_hex_color(args.color)
        _print_json(ctrl.set_lighting(effect=1, brightness=args.brightness, colorful=False, color_rgb=rgb))
        return 0

    if args.cmd == "effect":
        rgb = parse_hex_color(args.color) if args.color else None
        colorful = True if args.colorful else (False if rgb is not None else None)
        _print_json(
            ctrl.set_lighting(
                effect=args.id,
                brightness=args.brightness,
                speed=args.speed,
                colorful=colorful,
                color_rgb=rgb,
            )
        )
        return 0

    if args.cmd == "preset":
        res = ctrl.set_per_key(get_theme_colors(args.name), activate=True)
        res.pop("per_key", None)
        _print_json(res)
        return 0

    if args.cmd == "side":
        _print_json(ctrl.set_side_light(args.mode))
        return 0

    if args.cmd == "sleep":
        _print_json(ctrl.set_sleep_seconds(args.seconds))
        return 0

    if args.cmd == "restore":
        _print_json(ctrl.restore_backup())
        return 0

    # Default: run local Web UI
    ctx = AppContext()
    server = _ReusableHTTPServer((args.host, args.port), build_handler(ctx))
    url = f"http://{args.host}:{args.port}"
    print(f"狼蛛 AULA F75 灯光控制面板已启动：{url}", flush=True)
    print("按 Ctrl+C 停止服务。", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, lambda: _open_browser(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止动画与服务...")
    finally:
        ctx.animator.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
