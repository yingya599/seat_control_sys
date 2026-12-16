"""Run: python app.py. Demo mode needs Python 3.10+ only."""
import argparse
from collections import deque
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, ip_network
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser

from broker import Broker
from devices import DemoDevice, SerialDevice
from engine import RuleError, Seat

ROOT = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/ui.js": ("ui.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
LOGIN_DURATION_S = 12 * 60 * 60


def lan_addresses():
    """List local LAN candidates without selecting a VPN route's source address."""
    local_ranges = tuple(ip_network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    try:
        if sys.platform == "win32":
            command, pattern = ["ipconfig"], r"IPv4[^\r\n]*?:\s*([\d.]+)"
        elif sys.platform == "darwin":
            command, pattern = ["/sbin/ifconfig"], r"\binet\s+([\d.]+)"
        else:
            command, pattern = ["ip", "-4", "-o", "address", "show", "scope", "global"], r"\binet\s+([\d.]+)"
        output = subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=2)
        candidates = re.findall(pattern, output.decode(errors="replace"))
    except (OSError, subprocess.SubprocessError):
        try:
            candidates = [entry[4][0] for entry in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
        except OSError:
            candidates = []
    addresses = []
    for candidate in dict.fromkeys(candidates):
        try:
            address = IPv4Address(candidate)
        except ValueError:
            continue
        if any(address in network for network in local_ranges):
            addresses.append(str(address))
    return addresses


def serve(cfg, db, open_browser):
    if cfg["mode"] not in ("demo", "hardware") or cfg["light_source"] not in ("demo", "mqtt", "serial"):
        raise ValueError("配置中的 mode 或 light_source 无效。")
    if cfg["mode"] == "hardware" and (not cfg["serial_port"] or cfg["light_source"] == "demo"):
        raise ValueError("硬件模式需要实际串口和 mqtt 或 serial 读数来源。")
    if cfg["mode"] == "demo" and cfg["light_source"] == "serial":
        raise ValueError("serial 光照需要硬件模式。")
    if not 0 <= cfg["low_lx"] < cfg["high_lx"] <= 200000 or any(
        cfg[key] <= 0 for key in ("stable_samples", "offline_s", "idle_s", "warn_s", "extend_s", "arrival_s")
    ):
        raise ValueError("阈值或计时配置无效。")
    device = DemoDevice() if cfg["mode"] == "demo" else SerialDevice(cfg["serial_port"], cfg.get("require_lamp_feedback", True))
    seat = Seat(cfg, device, db)
    inbox = deque(maxlen=16)
    if cfg["light_source"] == "mqtt":
        Broker(cfg["mqtt_host"], cfg["mqtt_port"], cfg["mqtt_topic"], cfg["mqtt_user"],
               cfg["mqtt_password"], inbox.append)
    tokens, token_lock = {}, threading.Lock()
    stop = threading.Event()
    demo = {"light": "auto"}
    cloud = cfg.get("thingscloud", {})
    cloud_client = None
    if cloud.get("enabled"):
        from paho.mqtt import client as mqtt
        token, key = os.getenv("THINGSCLOUD_ACCESS_TOKEN"), os.getenv("THINGSCLOUD_PROJECT_KEY")
        if not (token and key and cloud.get("host")):
            raise ValueError("ThingsCloud 需要 host 和两个凭据环境变量。")
        cloud_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        cloud_client.username_pw_set(token, key)
        cloud_client.connect_async(cloud["host"], cloud.get("port", 1883), 60)
        cloud_client.loop_start()

    def update():
        last_sent = -float("inf")
        while not stop.is_set():
            if cfg["light_source"] == "demo" and demo["light"] != "offline":
                high = demo["light"] == "high" or (demo["light"] == "auto" and device.on)
                seat.sample(cfg["high_lx"] + 85 if high else cfg["low_lx"] * .65)
            if cfg["light_source"] == "mqtt":
                try:
                    seat.sample(inbox.pop())
                    inbox.clear()
                except IndexError:
                    pass
            if cfg["light_source"] == "serial":
                latest = None
                while True:
                    try:
                        latest = device.lux.get_nowait()
                    except queue.Empty:
                        break
                if latest is not None:
                    seat.sample(latest)
            with seat.lock:
                seat.tick()
                ready = seat.sensor_ready()
                environment = getattr(device, "environment", None)
                payload = {"switch_state": seat.lamp, "occupied": seat.owner is not None}
                if ready:
                    payload["illuminance"] = seat.lux
                if environment:
                    payload.update(zip(("temperature", "humidity"), environment))
            now = time.monotonic()
            if cloud_client and cloud_client.is_connected() and now - last_sent >= max(5, cloud.get("interval_s", 120)):
                cloud_client.publish("attributes", json.dumps({k: v for k, v in payload.items() if v is not None}))
                last_sent = now
            stop.wait(.5)

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, mime="application/json", cookie=None):
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(body)

        def json(self, status, value, cookie=None):
            self.send(status, json.dumps(value, ensure_ascii=False).encode(), cookie=cookie)

        def token(self):
            jar = cookies.SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except cookies.CookieError:
                return None
            return jar["seat"].value if "seat" in jar else None

        def user(self):
            with token_lock:
                item = tokens.get(self.token())
                return item[0] if item and item[1] > time.time() else None

        def do_GET(self):
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                self.send(200, (ROOT / "web" / name).read_bytes(), mime)
            elif self.path == "/api/state":
                with seat.lock:
                    user = self.user()
                    snapshot = seat.view(user) if user else None
                if not user:
                    self.json(401, {"error": "请登录。"})
                else:
                    self.json(200, {"user": user, **snapshot})
            elif self.path == "/api/events":
                if self.user() != "admin":
                    return self.json(403, {"error": "需要管理员权限。"})
                with seat.lock:
                    rows = seat.db.execute("SELECT ts, detail FROM events ORDER BY id").fetchall()
                self.json(200, [{"timestamp": ts, "event": detail} for ts, detail in rows])
            else:
                self.json(404, {"error": "页面不存在。"})

        def do_POST(self):
            origin = self.headers.get("Origin")
            if origin and origin not in ("http://" + self.headers.get("Host", ""), "https://" + self.headers.get("Host", "")):
                return self.json(403, {"error": "请求来源无效。"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 1 <= n <= 2048 or self.headers.get_content_type() != "application/json":
                    raise ValueError()
                data = json.loads(self.rfile.read(n))
                if not isinstance(data, dict):
                    raise ValueError()
            except (ValueError, UnicodeError):
                return self.json(400, {"error": "请求格式无效。"})
            if self.path == "/api/login":
                who = data.get("user")
                expected = cfg["accounts"].get(who) if isinstance(who, str) else None
                if not expected or not secrets.compare_digest(expected.encode(), str(data.get("password", "")).encode()):
                    return self.json(403, {"error": "账号或口令错误。"})
                browser_token = self.token()
                with seat.lock, token_lock:
                    now = time.time()
                    for key, (_, expiry) in list(tokens.items()):
                        if expiry <= now:
                            del tokens[key]
                    active_token = None
                    if who in ("A", "B"):
                        active_token = next((key for key, (account, _) in tokens.items() if account == who), None)
                    if active_token is None:
                        previous_login = tokens.get(browser_token)
                        if previous_login and previous_login[0] in ("A", "B"):
                            del tokens[browser_token]
                        token = secrets.token_urlsafe(32)
                        tokens[token] = who, now + LOGIN_DURATION_S
                    else:
                        token = active_token if active_token == browser_token else None
                if token is None:
                    return self.json(409, {"error": "该账号已在其他设备登录，请先在原设备退出。"})
                return self.json(200, {"user": who}, f"seat={token}; HttpOnly; SameSite=Strict; Path=/")
            cookie = None
            # Authorize and execute actions under the same seat lock as login and logout.
            with seat.lock:
                user = self.user()
                if not user:
                    status, payload = 401, {"error": "请登录。"}
                elif self.path == "/api/logout":
                    with token_lock:
                        tokens.pop(self.token(), None)
                    status, payload = 200, {}
                    cookie = "seat=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/"
                elif self.path == "/api/demo":
                    if user != "admin" or cfg["light_source"] != "demo":
                        status, payload = 403, {"error": "当前没有照度模拟权限。"}
                    elif data.get("light") not in ("auto", "high", "low", "offline"):
                        status, payload = 400, {"error": "光照选项无效。"}
                    else:
                        demo["light"] = data["light"]
                        status, payload = 200, {}
                elif self.path == "/api/action":
                    try:
                        seat.act(user, data.get("action"), data)
                    except RuleError as error:
                        status, payload = 409, {"error": str(error)}
                    else:
                        status, payload = 200, {"user": user, **seat.view(user)}
                else:
                    status, payload = 404, {"error": "接口不存在。"}
            self.json(status, payload, cookie)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer((cfg["host"], cfg["web_port"]), Handler)
    reader = threading.Thread(target=update, daemon=True)
    reader.start()
    port = server.server_port
    address = "127.0.0.1" if cfg["host"] == "0.0.0.0" else cfg["host"]
    url = f"http://{address}:{port}/"
    print(f"自习室工位 · {cfg['mode']} / {cfg['light_source']} · {url}", flush=True)
    if cfg["host"] == "0.0.0.0":
        for candidate in lan_addresses():
            print(f"手机网址（选电脑当前 Wi-Fi 的地址）：http://{candidate}:{port}/", flush=True)
    if open_browser:
        threading.Timer(.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if cloud_client:
            cloud_client.disconnect()
            cloud_client.loop_stop()
        server.server_close()
        if cfg["mode"] == "hardware":
            with seat.lock:
                device.lamp(False)
                device.screen("OFF", "-")
            device.stop.set()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "settings.json")
    parser.add_argument("--db", type=Path, default=ROOT / "seat.sqlite3")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    try:
        serve(json.loads(args.config.read_text(encoding="utf-8-sig")), args.db, args.open)
    except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
        raise SystemExit(f"启动失败：{exc}")
