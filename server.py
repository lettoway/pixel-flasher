#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  server.py —— 本地服务：托管网页 + 命令行刷机/预检/Root修补/历史快照接口
#
#  启动参数：
#   --no-browser   启动时不自动打开默认浏览器
#   --auto-exit    开启前端心跳超时自动退出（仅在无刷机任务运行时生效）
# =======================================================================

import os, sys, json, glob, socket, subprocess, shutil, threading, time, webbrowser
from paths import APP_DIR as HERE, BUNDLE_DIR, IMG_DIR as IMG, IS_FROZEN
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8000
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
ALLOWED_ORIGINS = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}
STATIC_ALLOW_EXT = {".html", ".js", ".mjs", ".css", ".json", ".txt", ".zip", ".sig", ".png", ".ico"}
STATIC_DENY_FILES = {"ai_assist.py", "server.py", "flash_stock.py", "update_images.py", "device_names.py"}

try:
    import flash_stock
except Exception as e:
    flash_stock = None
    _imp_err = str(e)

try:
    import update_images
except Exception as e:
    update_images = None

try:
    import main as app_main
except Exception as e:
    app_main = None

STATE = {
    "running": False,
    "lines": [],
    "done": False,
    "ok": False,
    "error": "",
    "progress": 0.0,
    "stage": "",
    "verifiedDevices": {},  # serial -> {serial, codename, system, sysKey, android, time}
}
STATE_LOCK = threading.Lock()
LAST_HEARTBEAT = [time.time()]

def push(line, progress=None, stage=None):
    with STATE_LOCK:
        if line and line != "__PROGRESS__":
            STATE["lines"].append(line)
        if len(STATE["lines"]) > 2000:
            STATE["lines"] = STATE["lines"][-2000:]
        if progress is not None:
            STATE["progress"] = progress
        if stage is not None:
            STATE["stage"] = stage

def _try_acquire_task(init_stage="开始", clear_serial=""):
    """原子抢占后台任务锁，消除检查与启动线程之间的 TOCTOU 竞态。"""
    with STATE_LOCK:
        if STATE["running"]:
            return False
        STATE.update({
            "running": True,
            "lines": [],
            "done": False,
            "ok": False,
            "error": "",
            "progress": 0.0,
            "stage": init_stage,
        })
        if clear_serial:
            STATE["verifiedDevices"].pop(clear_serial, None)
        elif clear_serial == "__ALL__":
            STATE["verifiedDevices"].clear()
        return True

def _run_bg_task(fn, params):
    try:
        if flash_stock is None:
            raise RuntimeError("flash_stock 模块加载失败：" + _imp_err)
        fn(params, push)
        with STATE_LOCK:
            STATE["ok"] = True
            STATE["stage"] = "完成"
    except Exception as e:
        push("❌ 失败：" + str(e))
        with STATE_LOCK:
            STATE["error"] = str(e)
            STATE["ok"] = False
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["done"] = True

def run_lock(params):
    serial = (params.get("serial") or "").strip()
    try:
        if flash_stock is None:
            raise RuntimeError("flash_stock 未加载")
        fb = flash_stock.ensure_fastboot(push)
        probe = flash_stock.probe_fastboot_device(push=push, preferred_serial=serial)
        if not probe.get("connected"):
            raise RuntimeError(probe.get("reason", "未检测到 fastboot 设备。"))
        devices = probe.get("devices") or []
        if len(devices) > 1 and not serial:
            raise RuntimeError(f"检测到多台设备（{', '.join(d['serial'] for d in devices)}），请先在界面选定目标序列号。")
        target_serial = probe["serial"]

        with STATE_LOCK:
            vmap = STATE.get("verifiedDevices") or {}
            verified = vmap.get(target_serial)
        if not verified:
            raise RuntimeError(
                f"安全拦截：设备 {target_serial}（{probe.get('product', '?')}）尚未通过第 5 步「验证系统」。"
                "请先开机进系统并验证该设备后再上锁，防止变砖！"
            )

        if probe.get("unlocked") == "no":
            push("ℹ️ 设备已经是上锁状态（unlocked=no），无需重复上锁。")
            with STATE_LOCK:
                STATE["ok"] = True
                STATE["stage"] = "done"
            return
        push(f"向设备 {target_serial} 发送 flashing lock…请立刻看手机屏幕，用音量键选 Lock the bootloader、电源键确认！")
        flash_stock.run_fb(fb, ["flashing", "lock"], push, timeout=120, check=True, serial=target_serial)
        push("✅ 上锁命令已完成。")
        with STATE_LOCK:
            STATE["ok"] = True
            STATE["stage"] = "done"
    except Exception as e:
        push("❌ 上锁失败：" + str(e))
        with STATE_LOCK:
            STATE["error"] = str(e)
            STATE["ok"] = False
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["done"] = True

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8") or "{}")
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _check_origin(self):
        host = (self.headers.get("Host") or "").lower()
        if host not in ALLOWED_HOSTS:
            self._send(403, json.dumps({"ok": False, "error": "invalid Host"}))
            return False
        origin = (self.headers.get("Origin") or "").lower()
        if origin and origin not in ALLOWED_ORIGINS:
            self._send(403, json.dumps({"ok": False, "error": "invalid Origin"}))
            return False
        return True

    def do_GET(self):
        LAST_HEARTBEAT[0] = time.time()
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        serial = (qs.get("serial", [""])[0] or "").strip()

        if path == "/api/flash-progress":
            with STATE_LOCK:
                self._send(200, json.dumps(STATE, ensure_ascii=False))
            return
        if path == "/api/verify-system":
            logs = []
            try:
                if flash_stock is None:
                    raise RuntimeError("flash_stock 未加载")
                info = flash_stock.verify_system(lambda m, **k: logs.append(m), serial=serial)
                dev_serial = info.get("_serial", "")
                rec = {
                    "serial": dev_serial,
                    "codename": info.get("_codename", "?"),
                    "system": info.get("_system", "?"),
                    "sysKey": info.get("_sysKey", "unknown"),
                    "android": info.get("_android", "?"),
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                with STATE_LOCK:
                    if dev_serial:
                        STATE["verifiedDevices"][dev_serial] = rec
                self._send(200, json.dumps({"ok": True, "info": info, "logs": logs}, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e), "logs": logs}, ensure_ascii=False))
            return
        if path == "/api/fastboot-probe":
            try:
                if flash_stock is None:
                    raise RuntimeError("flash_stock 未加载")
                res = flash_stock.probe_fastboot_device(preferred_serial=serial)
                self._send(200, json.dumps({"ok": True, **res}, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return
        if path == "/api/local-zips":
            zips = []
            if os.path.isdir(IMG):
                for p in sorted(glob.glob(os.path.join(IMG, "*.zip"))):
                    st = os.stat(p)
                    zips.append({"name": os.path.basename(p), "size": st.st_size})
            self._send(200, json.dumps({"ok": True, "zips": zips}, ensure_ascii=False))
            return
        if path == "/api/history":
            hist = flash_stock.load_history() if flash_stock else []
            for h in hist:
                zf = h.get("zipFile") or ""
                h["exists"] = bool(zf and os.path.isfile(os.path.join(IMG, os.path.basename(zf))))
            self._send(200, json.dumps({"ok": True, "history": hist}, ensure_ascii=False))
            return
        if path == "/api/devices":
            if update_images is None:
                self._send(200, json.dumps({"ok": False, "error": "update_images 未加载"}, ensure_ascii=False))
                return
            st = update_images.get_devices_state()
            self._send(200, json.dumps({"ok": True, **st}, ensure_ascii=False))
            return
        if path == "/api/schedule-status":
            if app_main is None:
                self._send(200, json.dumps({"ok": False, "enabled": False, "message": "计划任务模块未加载"}, ensure_ascii=False))
                return
            res = app_main.manage_schedule_api("status")
            self._send(200, json.dumps(res, ensure_ascii=False))
            return
        if path == "/api/ping":
            with STATE_LOCK:
                vdevs = dict(STATE.get("verifiedDevices") or {})
            self._send(200, json.dumps({"ok": True, "hasFastbootApi": flash_stock is not None, "verifiedDevices": vdevs}, ensure_ascii=False))
            return
        return self._serve_static(path)

    def do_POST(self):
        LAST_HEARTBEAT[0] = time.time()
        if not self._check_origin():
            return
        path = self.path.split("?")[0]
        params = self._read_json_body()

        if path == "/api/heartbeat":
            self._send(200, json.dumps({"ok": True}))
            return
        if path == "/api/preflight":
            try:
                if flash_stock is None:
                    raise RuntimeError("flash_stock 未加载")
                res = flash_stock.preflight_check(params)
                self._send(200, json.dumps(res, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "ready": False, "error": str(e), "checks": []}, ensure_ascii=False))
            return
        if path == "/api/root/extract-push":
            logs = []
            try:
                if flash_stock is None:
                    raise RuntimeError("flash_stock 未加载")
                res = flash_stock.extract_and_push_init_boot(params, lambda m, **k: logs.append(m))
                self._send(200, json.dumps({"ok": True, "logs": logs, **res}, ensure_ascii=False))
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "error": str(e), "logs": logs}, ensure_ascii=False))
            return
        if path == "/api/root/flash-patched":
            if not _try_acquire_task(init_stage="root-patch"):
                self._send(409, json.dumps({"ok": False, "error": "已有后台任务在运行"}))
                return
            threading.Thread(target=_run_bg_task, args=(flash_stock.pull_and_flash_patched_boot, params), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "started": True}))
            return
        if path == "/api/lock":
            serial = (params.get("serial") or "").strip()
            with STATE_LOCK:
                vdevs = STATE.get("verifiedDevices") or {}
                if not vdevs or (serial and serial not in vdevs):
                    self._send(400, json.dumps({
                        "ok": False,
                        "error": "安全拦截：目标设备尚未完成第 5 步「验证系统」。请先开机进系统并点击验证通过后再上锁，防止变砖！"
                    }, ensure_ascii=False))
                    return
            if not _try_acquire_task(init_stage="lock"):
                self._send(409, json.dumps({"ok": False, "error": "有任务在运行"}))
                return
            threading.Thread(target=run_lock, args=(params,), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "started": True}))
            return
        if path == "/api/update-images":
            if update_images is None:
                self._send(500, json.dumps({"ok": False, "error": "update_images 模块未加载"}, ensure_ascii=False))
                return
            if not _try_acquire_task(init_stage="update"):
                self._send(409, json.dumps({"ok": False, "error": "已有后台任务在运行（刷机或更新中）"}, ensure_ascii=False))
                return
            force_dl = bool(params.get("forceDownload", False))
            threading.Thread(
                target=_run_bg_task,
                args=(lambda p, push_fn: update_images.run_update_from_web(push_fn, force_download=force_dl), params),
                daemon=True
            ).start()
            self._send(200, json.dumps({"ok": True, "started": True}))
            return
        if path == "/api/devices":
            if update_images is None:
                self._send(500, json.dumps({"ok": False, "error": "update_images 未加载"}, ensure_ascii=False))
                return
            action = (params.get("action") or "").strip()
            code = (params.get("codename") or "").strip().lower()
            st = update_images.get_devices_state()
            cur = list(st["devices"])
            is_auto = bool(st["auto"])
            if action == "add" and code:
                if code not in cur:
                    cur.append(code)
            elif action == "remove" and code:
                cur = [c for c in cur if c != code]
            elif action == "auto":
                is_auto = bool(params.get("enabled", False))
            else:
                self._send(400, json.dumps({"ok": False, "error": "无效的操作参数"}, ensure_ascii=False))
                return
            to_save = (["auto"] + cur) if is_auto else cur
            update_images.save_devices_list(to_save)
            new_st = update_images.get_devices_state()
            self._send(200, json.dumps({"ok": True, **new_st}, ensure_ascii=False))
            return
        if path == "/api/schedule":
            if app_main is None:
                self._send(500, json.dumps({"ok": False, "error": "计划任务模块未加载"}, ensure_ascii=False))
                return
            action = (params.get("action") or "status").strip()
            if action not in ("create", "remove", "status"):
                self._send(400, json.dumps({"ok": False, "error": "无效的 action"}, ensure_ascii=False))
                return
            res = app_main.manage_schedule_api(
                action,
                freq=params.get("freq", "WEEKLY"),
                day=params.get("day", "SUN"),
                time_str=params.get("time", "03:00"),
                force=bool(params.get("force", False)),
            )
            self._send(200, json.dumps(res, ensure_ascii=False))
            return
        if path == "/api/flash-stock":
            serial = (params.get("serial") or "").strip()
            clear_key = serial if serial else "__ALL__"
            if not _try_acquire_task(init_stage="开始", clear_serial=clear_key):
                self._send(409, json.dumps({"ok": False, "error": "已有刷机任务在运行"}))
                return
            threading.Thread(target=_run_bg_task, args=(flash_stock.flash_stock_main, params), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "started": True}))
            return
        self._send(404, json.dumps({"ok": False, "error": "unknown api"}))

    def _serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/").replace("\\", "/")
        parts = [p for p in rel.split("/") if p]
        if any(p in ("..", ".") or p.startswith(".") for p in parts):
            self._send(403, "forbidden", "text/plain")
            return
        base = parts[-1] if parts else ""
        ext = os.path.splitext(base)[1].lower()
        if base in STATIC_DENY_FILES or ext not in STATIC_ALLOW_EXT:
            self._send(403, "forbidden", "text/plain")
            return
        full_ext = os.path.join(HERE, *parts)
        full_int = os.path.join(BUNDLE_DIR, *parts)
        full = full_ext if os.path.isfile(full_ext) else full_int
        if not os.path.isfile(full):
            self._send(404, "not found", "text/plain")
            return
        mime_map = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".txt": "text/plain; charset=utf-8",
        }
        ctype = mime_map.get(ext, "application/octet-stream")
        try:
            with open(full, "rb") as f:
                data = f.read()
            self._send(200, data, ctype)
        except Exception as e:
            self._send(500, str(e), "text/plain")

def _is_port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0

def _open_app_browser(url):
    """优先以 Edge/Chrome 独立应用窗口模式（--app=）启动，完整保留 WebUSB 能力；失败则回退默认浏览器。"""
    if sys.platform == "win32":
        candidates = [
            os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]
        for exe in candidates:
            if exe and os.path.isfile(exe):
                try:
                    subprocess.Popen([exe, f"--app={url}"], close_fds=True)
                    return
                except Exception:
                    pass
    else:
        for cmd in ("google-chrome", "chromium", "microsoft-edge"):
            exe = shutil.which(cmd)
            if exe:
                try:
                    subprocess.Popen([exe, f"--app={url}"], close_fds=True)
                    return
                except Exception:
                    pass
    try:
        webbrowser.open(url)
    except Exception:
        pass

def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    os.makedirs(HERE, exist_ok=True)
    os.chdir(HERE)
    url = f"http://localhost:{PORT}"
    auto_browser = ("--no-browser" not in args)
    # 打包成 .exe 后默认开启心跳自动退出（关闭网页 45 秒后自动释放后台进程），可用 --no-auto-exit 关闭
    auto_exit = ("--auto-exit" in args) or (IS_FROZEN and "--no-auto-exit" not in args)

    if _is_port_open(PORT):
        print(f"检测到服务已在 {url} 运行中，正在打开刷机台窗口…")
        if auto_browser:
            _open_app_browser(url)
        return

    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Pixel Flasher 服务已启动：{url}")
    print(f"数据与镜像目录：{HERE}")
    if auto_exit:
        print("（已启用自动退出守护：关闭刷机台窗口 45 秒后若无运行任务将自动退出。）")

    if auto_browser:
        threading.Timer(0.6, lambda: _open_app_browser(url)).start()

    if auto_exit:
        def _watchdog():
            while True:
                time.sleep(10)
                with STATE_LOCK:
                    busy = STATE["running"]
                if not busy and (time.time() - LAST_HEARTBEAT[0] > 45):
                    print("前端页面已关闭且无运行任务，自动退出服务…")
                    httpd.shutdown()
                    break
        threading.Thread(target=_watchdog, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止。")

if __name__ == "__main__":
    main()
