#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  flash_stock.py —— 命令行 fastboot/adb 刷机、预检、Root修补与历史快照
#
#  功能特性：
#   1) 多设备 serial 隔离：所有 fastboot/adb 命令均支持绑定指定序列号 (-s)
#   2) 干跑预检（preflight_check）：刷机前集中核验设备、解锁、board、SHA-256 与磁盘空间
#   3) 支持保留用户数据升级（Dirty Flash, wipe=False）与完整清空刷机（wipe=True）
#   4) Magisk / KernelSU init_boot.img 自动提取、推送手机、拉回与刷写
#   5) 刷机历史与回滚快照记录（images/history.json）
# =======================================================================

import os, sys, re, json, hashlib, shutil, threading, zipfile, subprocess, time, platform, urllib.request, glob

from paths import APP_DIR as HERE, IMG_DIR as IMG, VENDOR_DIR as VENDOR, PT_DIR
HISTORY_FILE = os.path.join(IMG, "history.json")
BOOT_EXTRACT_DIR = os.path.join(IMG, "_extracted_boot")

PT_URLS = {
    "win": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "mac": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
}

BOOT_PARTITIONS = [
    "boot", "init_boot", "dtbo", "vendor_boot", "vendor_kernel_boot",
    "pvmfw", "vbmeta", "vbmeta_system", "vbmeta_vendor", "dt", "recovery"
]
SYSTEM_PARTITIONS = [
    "product", "system", "system_ext", "system_dlkm", "system_other",
    "vendor", "vendor_dlkm", "odm", "odm_dlkm"
]

def _plat():
    s = platform.system().lower()
    if "windows" in s:
        return "win"
    if "darwin" in s:
        return "mac"
    return "linux"

def fastboot_path():
    exe = "fastboot.exe" if _plat() == "win" else "fastboot"
    p = os.path.join(PT_DIR, exe)
    return p if os.path.isfile(p) else None

def adb_path():
    exe = "adb.exe" if _plat() == "win" else "adb"
    p = os.path.join(PT_DIR, exe)
    return p if os.path.isfile(p) else None

def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def load_history():
    try:
        if os.path.isfile(HISTORY_FILE):
            with open(HISTORY_FILE, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
    except Exception:
        pass
    return []

def append_history(record):
    os.makedirs(IMG, exist_ok=True)
    hist = load_history()
    hist.insert(0, record)
    hist = hist[:50]  # 保留最近 50 条记录
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
    os.replace(tmp, HISTORY_FILE)

def _pick_adb_device(adb, serial=""):
    r = subprocess.run([adb, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    out = (r.stdout or "") + (r.stderr or "")
    if "unauthorized" in out.lower():
        raise RuntimeError("设备未授权 adb。请看手机屏幕，勾选『始终允许』并点『允许』USB 调试授权，然后重试。")
    devs = [ln.split("\t")[0].strip() for ln in out.splitlines() if ln.strip().endswith("\tdevice")]
    if not devs:
        raise RuntimeError("adb 没检测到已进系统的设备。请确认：①手机已正常开机进系统；②已开启『USB 调试』；③手机弹框点『允许』。")
    if serial:
        if serial not in devs:
            raise RuntimeError(f"指定的 ADB 设备 {serial} 未在线（当前在线：{', '.join(devs)}）。")
        return serial, out
    if len(devs) > 1:
        raise RuntimeError(f"检测到多台 ADB 设备（{', '.join(devs)}），请先拔掉多余设备或在界面选择目标序列号。")
    return devs[0], out

def verify_system(push, serial=""):
    """用 adb 读系统属性，判断已进系统 + 是 GrapheneOS 还是原厂 + 版本。"""
    adb = adb_path()
    if not adb:
        ensure_fastboot(push)
        adb = adb_path()
    if not adb:
        raise RuntimeError("找不到 adb。请先联网运行一次刷机或验证功能（会自动下载 platform-tools）。")
    push("$ adb devices")
    target_serial, out = _pick_adb_device(adb, serial=serial)
    for ln in out.strip().splitlines():
        push("  " + ln)

    props = [
        "ro.build.version.release", "ro.build.display.id", "ro.build.flavor",
        "ro.product.device", "ro.product.name", "ro.product.model",
        "ro.build.tags", "ro.build.type",
        "ro.build.version.security_patch", "ro.boot.verifiedbootstate",
        "ro.build.version.incremental", "ro.build.fingerprint"
    ]
    info = {}
    for p in props:
        rr = subprocess.run(
            [adb, "-s", target_serial, "shell", "getprop", p],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20
        )
        v = (rr.stdout or "").strip()
        info[p] = v
        if v:
            push(f"  {p} = {v}")

    disp = (info.get("ro.build.display.id", "") or "").strip()
    incr = (info.get("ro.build.version.incremental", "") or "").strip()
    is_datestamp = lambda s: bool(re.fullmatch(r"\d{8,12}", s))
    fp = (info.get("ro.build.fingerprint", "") or "").lower()
    if is_datestamp(disp) or is_datestamp(incr):
        sysname = "GrapheneOS"
        sys_key = "grapheneos"
    elif re.search(r"[a-z]", disp, re.I) or "." in disp:
        sysname = "原厂 Android（Google 官方）"
        sys_key = "stock"
    elif "graphene" in fp:
        sysname = "GrapheneOS"
        sys_key = "grapheneos"
    else:
        sysname = "未知（见上方属性，可自行判断）"
        sys_key = "unknown"
    info["_system"] = sysname
    info["_sysKey"] = sys_key
    info["_android"] = info.get("ro.build.version.release", "?")
    info["_codename"] = info.get("ro.product.device") or info.get("ro.product.name") or "?"
    info["_serial"] = target_serial
    push(f"✅ 已读到系统信息：{sysname}，Android {info['_android']}（{info['_codename']} / {target_serial}），系统正常运行。")
    return info

def ensure_fastboot(push):
    p = fastboot_path()
    if p:
        push("已就绪 fastboot：" + p)
        return p
    url = PT_URLS[_plat()]
    push("未找到 fastboot，正在下载 Google platform-tools…")
    push("  " + url)
    os.makedirs(VENDOR, exist_ok=True)
    zpath = os.path.join(VENDOR, "platform-tools.zip")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(zpath, "wb") as f:
            total = int(r.headers.get("Content-Length", 0))
            done = 0
            last = 0
            while True:
                b = r.read(1024 * 256)
                if not b:
                    break
                f.write(b)
                done += len(b)
                if total and done - last > total / 10:
                    last = done
                    push(f"  下载 {done * 100 // total}%")
        push("解压 platform-tools…")
        with zipfile.ZipFile(zpath) as zf:
            zf.extractall(VENDOR)
    finally:
        try:
            if os.path.exists(zpath):
                os.remove(zpath)
        except Exception:
            pass
    p = fastboot_path()
    if not p:
        raise RuntimeError("platform-tools 解压后仍找不到 fastboot")
    if _plat() != "win":
        for bin_path in (fastboot_path(), adb_path()):
            if bin_path:
                try:
                    os.chmod(bin_path, 0o755)
                except Exception:
                    pass
    push("fastboot 已就绪：" + p)
    return p

def run_fb(fb, args, push, timeout=1800, progress_base=None, progress_span=None, check=True, serial=""):
    """运行 fastboot 命令，若传入 serial 且非 devices 命令则自动附加 -s <serial>。"""
    full_args = (["-s", serial] + args) if (serial and args and args[0] != "devices") else args
    cmd = [fb] + full_args
    push("$ fastboot " + " ".join(full_args))
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        cwd=HERE, bufsize=1, universal_newlines=True,
        encoding="utf-8", errors="replace"
    )
    timed_out = [False]
    def _kill():
        timed_out[0] = True
        try:
            proc.kill()
        except Exception:
            pass
    timer = threading.Timer(timeout, _kill)
    timer.start()
    out_lines = []
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if line.strip():
                out_lines.append(line)
                push("  " + line)
                m = re.search(r"Sending sparse '[^']+'\s+(\d+)\s*/\s*(\d+)", line)
                if m and progress_base is not None and progress_span is not None:
                    try:
                        cur, tot = int(m.group(1)), int(m.group(2))
                        if tot > 0:
                            from_server_push_progress(push, progress_base + progress_span * cur / tot)
                    except Exception:
                        pass
        proc.wait()
    finally:
        timer.cancel()
        if proc.stdout:
            proc.stdout.close()

    if timed_out[0]:
        raise RuntimeError(f"fastboot 命令超时（>{timeout}s）：" + " ".join(full_args))
    out = "\n".join(out_lines)
    if check and proc.returncode != 0:
        raise RuntimeError(f"fastboot 命令失败（退出码 {proc.returncode}）：{' '.join(full_args)}")
    return proc.returncode, out

def from_server_push_progress(push, p):
    try:
        push("__PROGRESS__", progress=max(0.0, min(1.0, p)))
    except TypeError:
        pass

def getvar(fb, name, push, serial=""):
    _, out = run_fb(fb, ["getvar", name], push, timeout=30, check=False, serial=serial)
    m = re.search(re.escape(name) + r":\s*(\S+)", out)
    return m.group(1) if m else None

def probe_fastboot_device(push=None, preferred_serial=""):
    """探测所有已连接的 fastboot 设备，并返回目标设备详情（支持多设备隔离）。"""
    log_fn = push or (lambda *a, **k: None)
    fb = fastboot_path()
    if not fb:
        return {"connected": False, "devices": [], "reason": "fastboot 尚未下载（首次刷机或验证时会自动下载）"}
    _, out = run_fb(fb, ["devices"], log_fn, timeout=15, check=False)
    serials = []
    for ln in out.splitlines():
        parts = ln.strip().split()
        if len(parts) >= 2 and parts[1] == "fastboot":
            serials.append(parts[0])
    if not serials:
        return {"connected": False, "devices": [], "reason": "未检测到 fastboot 设备（若刚在网页连接过，请先点「释放设备」）"}

    dev_list = []
    for s in serials:
        prod = getvar(fb, "product", log_fn, serial=s) or "?"
        unl = getvar(fb, "unlocked", log_fn, serial=s) or "?"
        sl = getvar(fb, "current-slot", log_fn, serial=s) or "?"
        us = getvar(fb, "is-userspace", log_fn, serial=s) or "no"
        dev_list.append({
            "serial": s,
            "product": prod,
            "unlocked": unl,
            "slot": sl,
            "mode": "fastbootd" if us == "yes" else "bootloader",
        })

    chosen = None
    if preferred_serial:
        for d in dev_list:
            if d["serial"] == preferred_serial:
                chosen = d
                break
    if not chosen:
        chosen = dev_list[0]

    return {
        "connected": True,
        "devices": dev_list,
        **chosen,
    }

def wait_state(fb, want_userspace, push, timeout=180, serial=""):
    want = "yes" if want_userspace else "no"
    label = "fastbootd" if want_userspace else "bootloader"
    push(f"等待设备进入 {label} 模式…")
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            _, out = run_fb(fb, ["getvar", "is-userspace"], push, timeout=15, check=False, serial=serial)
            m = re.search(r"is-userspace:\s*(\S+)", out)
            if m and m.group(1) == want:
                push(f"✅ 已进入 {label}。")
                return True
        except RuntimeError:
            pass
        time.sleep(2)
    raise RuntimeError(f"等待 {label} 超时")

def _read_board_from_zip(zip_path):
    """快速从 zip（外层或嵌套 image-*.zip）读取 android-info.txt 的 board 列表，无需全量解压。"""
    with zipfile.ZipFile(zip_path) as zf:
        for n in zf.namelist():
            if n.endswith("android-info.txt"):
                txt = zf.read(n).decode("utf-8", "ignore")
                m = re.search(r"require\s+board=(\S+)", txt)
                return [b.strip() for b in m.group(1).split("|")] if m else []
        nested = [n for n in zf.namelist() if re.search(r"(?:^|/)image-.+\.zip$", n)]
        if nested:
            with zf.open(nested[0]) as nf:
                with zipfile.ZipFile(nf) as izf:
                    for n in izf.namelist():
                        if n.endswith("android-info.txt"):
                            txt = izf.read(n).decode("utf-8", "ignore")
                            m = re.search(r"require\s+board=(\S+)", txt)
                            return [b.strip() for b in m.group(1).split("|")] if m else []
    return []

def _resolve_zip_candidate(product, osname, custom_zip_name=""):
    """查找目标镜像路径及 manifest 中记录的预期 SHA-256 与版本。"""
    expected_sha = ""
    ver = ""
    zip_path = None
    manifest_path = os.path.join(IMG, "manifest.json")
    man = {}
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, encoding="utf-8") as f:
                man = json.load(f)
        except Exception:
            pass

    if custom_zip_name:
        safe_name = os.path.basename(custom_zip_name)
        cand = os.path.join(IMG, safe_name)
        if not os.path.isfile(cand):
            raise RuntimeError(f"指定的本地镜像文件不存在：images/{safe_name}")
        zip_path = cand
        # 若该文件恰好在 manifest 中有记录，也取出 expected_sha 供校验
        for sec_name in ("graphene", "stock"):
            for _, entry in (man.get(sec_name) or {}).items():
                if entry.get("file") == f"images/{safe_name}":
                    expected_sha = (entry.get("sha256") or "").strip().lower()
                    ver = entry.get("version") or entry.get("ver") or ""
    else:
        sec = man.get("graphene" if osname == "grapheneos" else "stock", {})
        entry = sec.get(product) if product else None
        if entry and entry.get("file"):
            cand = os.path.join(HERE, entry["file"])
            if os.path.isfile(cand):
                zip_path = cand
                expected_sha = (entry.get("sha256") or "").strip().lower()
                ver = entry.get("version") or entry.get("ver") or ""

    if not zip_path:
        tag = "grapheneos" if osname == "grapheneos" else "stock"
        pattern = f"*{product}*{tag}*.zip" if product else f"*{tag}*.zip"
        zips = sorted(glob.glob(os.path.join(IMG, pattern)), key=os.path.getmtime, reverse=True)
        if not zips:
            raise RuntimeError(f"images/ 里找不到匹配机型 {product or '?'} 的 {tag} 镜像包")
        zip_path = zips[0]

    return zip_path, expected_sha, ver

def _select_and_verify_zip(product, osname, push, custom_zip_name=""):
    zip_path, expected_sha, ver = _resolve_zip_candidate(product, osname, custom_zip_name)
    if expected_sha:
        push("正在校验本地镜像 SHA-256…")
        actual = _sha256_file(zip_path)
        if actual.lower() != expected_sha:
            raise RuntimeError(f"镜像 SHA-256 校验失败，拒绝刷入！\n预期：{expected_sha}\n实际：{actual}")
        push("✅ 镜像 SHA-256 校验通过。")
    else:
        actual = _sha256_file(zip_path)
        push(f"ℹ️ 镜像 SHA-256：{actual}（未配置预期值，将通过 android-info.txt 核对机型）")
    return zip_path, actual, ver

def preflight_check(params):
    """聚合干跑预检：集中返回 5 项安全门禁检查结果供前端展示。"""
    osname = params.get("os", "stock")
    custom_zip = (params.get("zipFile") or "").strip()
    preferred_serial = (params.get("serial") or "").strip()
    verify_sha = bool(params.get("verifySha", False))

    checks = []
    # 1. 设备连接与多设备检查
    probe = probe_fastboot_device(preferred_serial=preferred_serial)
    devices = probe.get("devices") or []
    if not probe.get("connected"):
        checks.append({"key": "device", "ok": False, "label": "Fastboot 设备连接", "detail": probe.get("reason", "未连接")})
        product = ""
        serial = ""
        unlocked = "?"
    elif len(devices) > 1 and not preferred_serial:
        checks.append({
            "key": "device", "ok": False, "label": "Fastboot 设备连接",
            "detail": f"检测到 {len(devices)} 台设备（{', '.join(d['serial'] for d in devices)}），请在下拉框选定目标序列号"
        })
        product = probe.get("product", "")
        serial = ""
        unlocked = probe.get("unlocked", "?")
    else:
        product = probe.get("product", "")
        serial = probe.get("serial", "")
        unlocked = probe.get("unlocked", "?")
        checks.append({
            "key": "device", "ok": True, "label": "Fastboot 设备连接",
            "detail": f"已就绪：{product}（序列号 {serial}，当前槽位 {probe.get('slot', '?')}，模式 {probe.get('mode', '?')}）"
        })

    # 2. Bootloader 解锁检查
    if not probe.get("connected"):
        checks.append({"key": "unlock", "ok": False, "label": "Bootloader 解锁状态", "detail": "等待设备连接后检测"})
    elif unlocked == "yes":
        checks.append({"key": "unlock", "ok": True, "label": "Bootloader 解锁状态", "detail": "已解锁（unlocked=yes）"})
    elif unlocked == "no":
        checks.append({"key": "unlock", "ok": False, "label": "Bootloader 解锁状态", "detail": "未解锁（unlocked=no），请先完成第 3 步解锁"})
    else:
        checks.append({"key": "unlock", "ok": False, "label": "Bootloader 解锁状态", "detail": f"状态未知（{unlocked}），请确认已在 bootloader 模式"})

    # 3 & 4. 镜像包匹配、android-info.txt board 核对与 SHA-256
    zip_path = None
    try:
        zip_path, expected_sha, ver = _resolve_zip_candidate(product, osname, custom_zip)
        bname = os.path.basename(zip_path)
        size_gb = os.path.getsize(zip_path) / (1024 ** 3)
        boards = _read_board_from_zip(zip_path)
        if product and boards and product not in boards:
            checks.append({
                "key": "board", "ok": False, "label": "镜像与机型匹配",
                "detail": f"机型不匹配！镜像 {bname} 仅支持 {','.join(boards)}，当前设备为 {product}"
            })
        else:
            board_note = f"board={','.join(boards)}" if boards else "未含 board 限制"
            checks.append({
                "key": "board", "ok": True, "label": "镜像与机型匹配",
                "detail": f"{bname}（{size_gb:.2f} GB，{board_note}）"
            })

        if verify_sha and expected_sha:
            actual = _sha256_file(zip_path)
            if actual.lower() == expected_sha.lower():
                checks.append({"key": "sha", "ok": True, "label": "镜像完整性校验", "detail": f"SHA-256 严格一致（{actual[:16]}…）"})
            else:
                checks.append({"key": "sha", "ok": False, "label": "镜像完整性校验", "detail": "SHA-256 不符，文件可能损坏或被篡改！"})
        elif expected_sha:
            checks.append({"key": "sha", "ok": True, "label": "镜像完整性校验", "detail": f"manifest 已记录官方校验值（{expected_sha[:16]}…，刷机时自动复核）"})
        else:
            checks.append({"key": "sha", "ok": True, "label": "镜像完整性校验", "detail": "手动/未登记镜像包（无预期哈希，刷机前将核对内部结构）"})
    except Exception as e:
        checks.append({"key": "board", "ok": False, "label": "镜像与机型匹配", "detail": str(e)})
        checks.append({"key": "sha", "ok": False, "label": "镜像完整性校验", "detail": "未找到可用镜像包"})

    # 5. 磁盘剩余空间检查
    try:
        free_gb = shutil.disk_usage(IMG).free / (1024 ** 3)
        if free_gb >= 10.0:
            checks.append({"key": "disk", "ok": True, "label": "本地解压磁盘空间", "detail": f"可用 {free_gb:.1f} GB（满足 >= 10 GB 要求）"})
        else:
            checks.append({"key": "disk", "ok": False, "label": "本地解压磁盘空间", "detail": f"仅剩 {free_gb:.1f} GB，至少需要 10 GB 临时解压空间"})
    except Exception as e:
        checks.append({"key": "disk", "ok": True, "label": "本地解压磁盘空间", "detail": f"跳过检测（{e}）"})

    all_ok = all(c["ok"] for c in checks)
    return {"ok": True, "ready": all_ok, "checks": checks, "probe": probe}

# ---- Magisk / KernelSU init_boot.img 助手 ----
def extract_and_push_init_boot(params, push):
    """从选定镜像提取 init_boot.img（或 boot.img），保存本地副本并推送到手机 /sdcard/Download/。"""
    osname = params.get("os", "stock")
    custom_zip = (params.get("zipFile") or "").strip()
    serial = (params.get("serial") or "").strip()

    adb = adb_path()
    if not adb:
        ensure_fastboot(push)
        adb = adb_path()
    if not adb:
        raise RuntimeError("找不到 adb，无法推送镜像到手机。")

    target_serial, _ = _pick_adb_device(adb, serial=serial)
    rr = subprocess.run([adb, "-s", target_serial, "shell", "getprop", "ro.product.device"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    product = (rr.stdout or "").strip()

    zip_path, _, ver = _resolve_zip_candidate(product, osname, custom_zip)
    push(f"正在从 {os.path.basename(zip_path)} 提取 init_boot.img…")
    os.makedirs(BOOT_EXTRACT_DIR, exist_ok=True)

    target_part = "init_boot"
    extracted_bytes = None
    with zipfile.ZipFile(zip_path) as zf:
        # 优先在嵌套 image-*.zip 中找 init_boot.img，其次 boot.img
        nested = [n for n in zf.namelist() if re.search(r"(?:^|/)image-.+\.zip$", n)]
        if nested:
            with zf.open(nested[0]) as nf:
                with zipfile.ZipFile(nf) as izf:
                    for part in ("init_boot", "boot"):
                        cand = [n for n in izf.namelist() if re.match(rf"(?:.*/)?{part}\.img$", n)]
                        if cand:
                            target_part = part
                            extracted_bytes = izf.read(cand[0])
                            break
        else:
            for part in ("init_boot", "boot"):
                cand = [n for n in zf.namelist() if re.match(rf"(?:.*/)?{part}\.img$", n)]
                if cand:
                    target_part = part
                    extracted_bytes = zf.read(cand[0])
                    break

    if not extracted_bytes:
        raise RuntimeError("该镜像包中未找到 init_boot.img 或 boot.img。")

    tag = ver or time.strftime("%Y%m%d")
    out_name = f"{target_part}_{product or 'pixel'}_{osname}_{tag}.img"
    local_out = os.path.join(BOOT_EXTRACT_DIR, out_name)
    with open(local_out, "wb") as f:
        f.write(extracted_bytes)
    push(f"✅ 已提取本地副本：images/_extracted_boot/{out_name}（{len(extracted_bytes) / (1024*1024):.1f} MB）")

    remote_path = f"/sdcard/Download/{out_name}"
    pr = subprocess.run([adb, "-s", target_serial, "push", local_out, remote_path],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if pr.returncode != 0:
        raise RuntimeError(f"adb push 失败：{(pr.stderr or pr.stdout).strip()}")
    push(f"📲 已推送至手机：{remote_path}")
    return {"partition": target_part, "fileName": out_name, "remotePath": remote_path, "serial": target_serial}

def pull_and_flash_patched_boot(params, push):
    """自动从手机 /sdcard/Download/ 拉取最新 Magisk/KernelSU 修补镜像并在 Fastboot 模式下刷入。"""
    serial = (params.get("serial") or "").strip()
    partition = params.get("partition") or "init_boot"
    if partition not in ("init_boot", "boot"):
        raise RuntimeError("仅允许刷入 init_boot 或 boot 分区")

    os.makedirs(BOOT_EXTRACT_DIR, exist_ok=True)
    adb = adb_path()
    fb = ensure_fastboot(push)

    # 1) 若 ADB 在线，自动检索并拉取 /sdcard/Download/ 下最新的 magisk_patched / kernelsu_patched 镜像，并重启进 bootloader
    pulled_local = None
    if adb:
        try:
            adb_serial, _ = _pick_adb_device(adb, serial=serial)
            ls_r = subprocess.run(
                [adb, "-s", adb_serial, "shell", "ls -t /sdcard/Download/*patched*.img 2>/dev/null"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20
            )
            cands = [ln.strip() for ln in (ls_r.stdout or "").splitlines() if ln.strip().endswith(".img")]
            if cands:
                remote_img = cands[0]
                local_img = os.path.join(BOOT_EXTRACT_DIR, os.path.basename(remote_img))
                push(f"发现手机端修补镜像：{remote_img}，正在拉取…")
                pr = subprocess.run([adb, "-s", adb_serial, "pull", remote_img, local_img],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                if pr.returncode != 0:
                    raise RuntimeError(f"adb pull 失败：{(pr.stderr or pr.stdout).strip()}")
                pulled_local = local_img
                push(f"✅ 已拉取到本地：images/_extracted_boot/{os.path.basename(local_img)}")
                push("正在通过 adb reboot bootloader 重启手机进入 Fastboot 模式…")
                subprocess.run([adb, "-s", adb_serial, "reboot", "bootloader"], timeout=20)
                time.sleep(5)
        except RuntimeError as e:
            if "未授权" in str(e) or "多台" in str(e):
                raise
            push(f"ℹ️ ADB 未在线（{e}），将直接检查本地已拉取的修补镜像与 Fastboot 连接…")

    # 2) 若未刚从 ADB 拉取，则查找本地 _extracted_boot/*patched*.img 最新文件
    if not pulled_local:
        local_cands = sorted(glob.glob(os.path.join(BOOT_EXTRACT_DIR, "*patched*.img")), key=os.path.getmtime, reverse=True)
        if not local_cands:
            raise RuntimeError("未在手机 /sdcard/Download/ 或本地 images/_extracted_boot/ 找到 *patched*.img 修补镜像。")
        pulled_local = local_cands[0]
        push(f"使用本地修补镜像：{os.path.basename(pulled_local)}")

    # 校验镜像大小合理性（Pixel init_boot/boot 通常在 8MB ~ 128MB 之间）
    sz = os.path.getsize(pulled_local)
    if sz < 4 * 1024 * 1024 or sz > 256 * 1024 * 1024:
        raise RuntimeError(f"修补镜像大小异常（{sz} 字节），已拒绝刷入以防损坏引导分区。")

    # 3) 等待进入 bootloader 并刷入
    wait_state(fb, False, push, timeout=60, serial=serial)
    unlocked = getvar(fb, "unlocked", push, serial=serial)
    if unlocked == "no":
        raise RuntimeError("Bootloader 未解锁（unlocked=no），无法刷入修补镜像。")

    push(f"正在刷入修补后的 {partition} 分区…")
    run_fb(fb, ["flash", partition, pulled_local], push, timeout=120, check=True, serial=serial)
    push(f"✅ {partition} 修补镜像刷入完成！请在手机上选 Start 重启进入系统确认 Root 生效。", progress=1.0, stage="done")

def extract_images(zip_path, push):
    tmp = os.path.join(IMG, "_stock_extract")
    os.makedirs(tmp, exist_ok=True)
    got = {}
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        nested = [n for n in names if re.search(r"(?:^|/)image-.+\.zip$", n)]
        bl = [n for n in names if re.search(r"(?:^|/)bootloader-.+\.img$", n)]
        rd = [n for n in names if re.search(r"(?:^|/)radio-.+\.img$", n)]
        for n in bl:
            dst = os.path.join(tmp, "bootloader.img")
            _extract_one(zf, n, dst)
            got["bootloader"] = dst
        for n in rd:
            dst = os.path.join(tmp, "radio.img")
            _extract_one(zf, n, dst)
            got["radio"] = dst
        for n in names:
            if n.endswith("avb_pkmd.bin"):
                dst = os.path.join(tmp, "avb_pkmd.bin")
                _extract_one(zf, n, dst)
                got["avb_pkmd"] = dst
            elif n.endswith("android-info.txt"):
                _extract_one(zf, n, os.path.join(tmp, "android-info.txt"))

        if nested:
            push("检测到【嵌套 image.zip】结构（原厂/factory 包），解包…")
            inner_path = os.path.join(tmp, "image.zip")
            _extract_one(zf, nested[0], inner_path)
        else:
            push("检测到【扁平】结构（GrapheneOS install 包），直接从外层解各分区…")
            for n in names:
                mm = re.match(r"(?:.*/)?([a-z0-9_]+)\.img$", n)
                if mm:
                    part = mm.group(1)
                    if part in ("bootloader", "radio"):
                        continue
                    dst = os.path.join(tmp, part + ".img")
                    _extract_one(zf, n, dst)
                    got[part] = dst

    if nested:
        inner_zip = os.path.join(tmp, "image.zip")
        with zipfile.ZipFile(inner_zip) as izf:
            for n in izf.namelist():
                if n.endswith("android-info.txt"):
                    _extract_one(izf, n, os.path.join(tmp, "android-info.txt"))
                mm = re.match(r"(?:.*/)?([a-z0-9_]+)\.img$", n)
                if mm:
                    part = mm.group(1)
                    dst = os.path.join(tmp, part + ".img")
                    _extract_one(izf, n, dst)
                    got[part] = dst
        try:
            os.remove(inner_zip)
        except Exception:
            pass

    push(f"解包完成，共 {len([k for k in got if k != 'avb_pkmd'])} 个分区镜像" + ("（含 avb_custom_key）" if "avb_pkmd" in got else "") + "。")
    return tmp, got

def _extract_one(zf, name, dst):
    with zf.open(name) as fi, open(dst, "wb") as fo:
        while True:
            b = fi.read(4 * 1024 * 1024)
            if not b:
                break
            fo.write(b)

def flash_stock_main(params, push):
    wipe = bool(params.get("wipe", True))
    osname = params.get("os", "stock")
    custom_zip = (params.get("zipFile") or "").strip()
    preferred_serial = (params.get("serial") or "").strip()
    label = "GrapheneOS" if osname == "grapheneos" else "原厂"
    mode_desc = "清空数据全新刷机" if wipe else "保留数据升级（Dirty Flash）"
    push(f"=== 命令行刷{label}开始（{mode_desc}）===")
    fb = ensure_fastboot(push)

    try:
        free_gb = shutil.disk_usage(IMG).free / (1024 ** 3)
        if free_gb < 10.0:
            raise RuntimeError(f"磁盘可用空间不足（仅剩 {free_gb:.1f} GB，解包镜像至少需要 10 GB），请先清理磁盘。")
    except RuntimeError:
        raise
    except Exception:
        pass

    probe = probe_fastboot_device(push=push, preferred_serial=preferred_serial)
    if not probe.get("connected"):
        raise RuntimeError(probe.get("reason", "未检测到 fastboot 设备。"))
    devices = probe.get("devices") or []
    if len(devices) > 1 and not preferred_serial:
        raise RuntimeError(f"检测到多台 fastboot 设备（{', '.join(d['serial'] for d in devices)}），请先在界面下拉框指定目标设备序列号！")

    serial = probe["serial"]
    product = probe["product"]
    slot_before = probe.get("slot", "?")
    if not product or product == "?":
        raise RuntimeError("无法读取设备代号（product），拒绝继续刷机。")
    push(f"目标设备：{product}（序列号 {serial}，当前槽位 {slot_before}）")

    if probe.get("unlocked") == "no":
        raise RuntimeError("Bootloader 未解锁（unlocked=no）。请先解锁后再刷。")

    zip_path, zip_sha, zip_ver = _select_and_verify_zip(product, osname, push, custom_zip_name=custom_zip)
    zip_bname = os.path.basename(zip_path)
    push(f"{label}包：{zip_bname}")

    tmp = os.path.join(IMG, "_stock_extract")
    shutil.rmtree(tmp, ignore_errors=True)
    flash_ok = False
    err_msg = ""
    slot_after = slot_before
    try:
        tmp, got = extract_images(zip_path, push)

        ai_path = os.path.join(tmp, "android-info.txt")
        if os.path.isfile(ai_path):
            with open(ai_path, encoding="utf-8", errors="ignore") as f:
                m = re.search(r"require\s+board=(\S+)", f.read())
                if m:
                    boards = [b.strip() for b in m.group(1).split("|")]
                    if product not in boards:
                        raise RuntimeError(f"机型不匹配！镜像要求 board={m.group(1)}，当前设备为 {product}，已禁止刷入。")
                    push(f"✅ android-info.txt 机型校验通过（{product}）。")

        super_parts = sorted([k for k in got if re.match(r"^super_\d+$", k)], key=lambda s: int(s.split("_")[1]))
        is_gos = ("avb_pkmd" in got) and bool(super_parts)

        def fbrun(args, **kw):
            return run_fb(fb, args, push, serial=serial, **kw)

        if is_gos:
            push("按 GrapheneOS 官方序列刷机（a/b 槽位处理是关键）。", stage="gos")
            if "bootloader" not in got:
                raise RuntimeError("缺 bootloader 镜像")
            blimg = got["bootloader"]

            for rnd in (1, 2):
                push(f"刷 bootloader 到对侧槽并切换（第 {rnd}/2 遍）…", stage="bootloader")
                fbrun(["flash", "--slot=other", "bootloader", blimg])
                fbrun(["--set-active=other"])
                fbrun(["reboot-bootloader"])
                time.sleep(5)
                wait_state(fb, False, push, serial=serial)

            push("设置 active 槽为 A（super 布局要求）…")
            fbrun(["--set-active=a"])
            cur = getvar(fb, "current-slot", push, serial=serial)
            if cur and cur != "a":
                raise RuntimeError(f"设置槽位失败：current-slot={cur}，期望 a，已中止防止变砖。")
            slot_after = cur or "a"

            if "radio" in got:
                push("刷 radio…", stage="radio")
                fbrun(["flash", "radio", got["radio"]])
                fbrun(["reboot-bootloader"])
                time.sleep(5)
                wait_state(fb, False, push, serial=serial)

            push("刷 avb_custom_key 及清理分区…")
            fbrun(["erase", "avb_custom_key"], check=False)
            fbrun(["flash", "avb_custom_key", got["avb_pkmd"]])
            for cmd in (["oem", "uart", "disable"], ["erase", "fips"], ["erase", "dpm_a"], ["erase", "dpm_b"]):
                fbrun(cmd, check=False)

            fbrun(["snapshot-update", "cancel"], check=False)

            push("刷 boot / vbmeta 等分区…", stage="boot-partitions")
            for part in ["boot", "init_boot", "dtbo", "vendor_kernel_boot", "pvmfw", "vendor_boot", "vbmeta"]:
                if part in got:
                    fbrun(["flash", part, got[part]])

            if wipe:
                push("擦除 userdata 与 metadata…")
                fbrun(["erase", "userdata"])
                fbrun(["erase", "metadata"])
            else:
                push("⏭️ 保留数据模式（Dirty Flash）：跳过擦除 userdata 与 metadata。")

            push(f"刷 super（{len(super_parts)} 个分片）…", stage="super")
            for i2, sp in enumerate(super_parts):
                push(f"  super {i2+1}/{len(super_parts)}…")
                base = 0.5 + 0.45 * i2 / len(super_parts)
                span = 0.45 / len(super_parts)
                fbrun(["flash", "super", got[sp]], progress_base=base, progress_span=span)

            push(f"✅ {label} 刷写完成！active 槽=A。现在手机上选 Start 重启验证。", progress=1.0, stage="done")
        else:
            if "bootloader" in got:
                push("[1/5] 刷 bootloader…", stage="bootloader")
                fbrun(["flash", "bootloader", got["bootloader"]])
                fbrun(["reboot", "bootloader"])
                time.sleep(3)
                wait_state(fb, False, push, serial=serial)
            if "radio" in got:
                push("[2/5] 刷 radio…", stage="radio")
                fbrun(["flash", "radio", got["radio"]])
                fbrun(["reboot", "bootloader"])
                time.sleep(3)
                wait_state(fb, False, push, serial=serial)

            fbrun(["snapshot-update", "cancel"], check=False)

            push("[3/5] 刷引导/vbmeta 等分区…", stage="boot-partitions")
            for part in BOOT_PARTITIONS:
                if part in got:
                    fbrun(["flash", part, got[part]])

            push("擦除自定义 AVB key（回原厂必做，否则上锁会变砖）…")
            fbrun(["erase", "avb_custom_key"], check=False)
            if "avb_pkmd" in got:
                fbrun(["flash", "avb_custom_key", got["avb_pkmd"]])

            if "super_empty" in got:
                push("[4/5] 切 fastbootd 并初始化 super 分区表（wipe-super）…", stage="super")
                fbrun(["reboot", "fastboot"])
                time.sleep(3)
                wait_state(fb, True, push, serial=serial)
                fbrun(["wipe-super", got["super_empty"]])

            if any(p in got for p in SYSTEM_PARTITIONS):
                push("[5/5] 刷逻辑分区…", stage="system")
                for part in SYSTEM_PARTITIONS:
                    if part in got:
                        fbrun(["flash", part, got[part]])

            if wipe:
                push("格式化 userdata（-w）…")
                fbrun(["-w"])
            else:
                push("⏭️ 保留数据模式（Dirty Flash）：跳过格式化 userdata（-w）。")

            push("切回 bootloader…")
            fbrun(["reboot", "bootloader"])
            time.sleep(3)
            wait_state(fb, False, push, serial=serial)
            slot_after = getvar(fb, "current-slot", push, serial=serial) or slot_before
            push(f"✅ {label} 刷写完成！手机上选 Start 重启验证。", progress=1.0, stage="done")

        flash_ok = True
    except Exception as e:
        err_msg = str(e)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            append_history({
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "serial": serial,
                "product": product,
                "os": "grapheneos" if is_gos else osname,
                "zipFile": zip_bname,
                "version": zip_ver,
                "sha256": zip_sha,
                "wipe": wipe,
                "slotBefore": slot_before,
                "slotAfter": slot_after,
                "ok": flash_ok,
                "error": err_msg,
            })
        except Exception:
            pass
