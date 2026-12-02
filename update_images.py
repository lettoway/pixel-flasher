#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  update_images.py —— 本地镜像仓库自动更新脚本
#
#  新特性：
#   - 原厂 Google 镜像全自动 HTTP Range 断点续传下载器：
#     自动访问官方页面握手获取动态 Cookie 并携带浏览器请求头直下，支持断线续传；
#     仅当 Google 策略变更导致直下被拦截时，自动降级为默认浏览器半自动模式。
#   - GrapheneOS 自动调用系统自带 ssh-keygen 验证官方 Ed25519 签名。
#   - 优先选取国际通用版原厂镜像（跳过 Verizon/KDDI/SoftBank 等专版）。
# =======================================================================

import os, sys, re, json, glob, hashlib, zipfile, subprocess, http.cookiejar, urllib.request, urllib.error, shutil, time

try:
    from device_names import build_name_map, register_discovered_names
except Exception:
    def build_name_map(logger=None, interactive=False):
        return {}
    def register_discovered_names(pairs, logger=None):
        return 0

try:
    import ai_assist
except Exception:
    ai_assist = None

from paths import APP_DIR as HERE, IMG_DIR as IMG, VENDOR_DIR as VENDOR, resolve_read_file
os.makedirs(IMG, exist_ok=True)
os.makedirs(VENDOR, exist_ok=True)

def _load_shared_settings():
    p = resolve_read_file("settings.json")
    try:
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}

_SHARED = _load_shared_settings()
_GOS_CFG = _SHARED.get("grapheneos") or {}

LIB_URLS = (_SHARED.get("lib") or {}).get("cdn") or [
    "https://cdn.jsdelivr.net/npm/android-fastboot@1.1.3/dist/fastboot.min.mjs",
    "https://unpkg.com/android-fastboot@1.1.3/dist/fastboot.min.mjs",
]
LIB_DEST = os.path.join(VENDOR, "fastboot.min.mjs")

GOS_META = _GOS_CFG.get("metaUrlTemplate") or "https://releases.grapheneos.org/{c}-stable"
GOS_INSTALL_ZIP = _GOS_CFG.get("installZipTemplate") or "https://releases.grapheneos.org/{c}-install-{v}.zip"
GOS_FACTORY_ZIP = _GOS_CFG.get("factoryZipTemplate") or "https://releases.grapheneos.org/{c}-factory-{v}.zip"
GOS_INSTALL_SIG = _GOS_CFG.get("installSigTemplate") or "https://releases.grapheneos.org/{c}-install-{v}.zip.sig"
GOS_FACTORY_SIG = _GOS_CFG.get("factorySigTemplate") or "https://releases.grapheneos.org/{c}-factory-{v}.zip.sig"
GOS_ALLOWED_SIGNER = (
    _GOS_CFG.get("allowedSigner")
    or "contact@grapheneos.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIUg/m5CoP83b0rfSCzYSVA4cw4ir49io5GPoxbgxdJE"
)
STOCK_PAGE = "https://developers.google.com/android/images"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"}
STOCK_COOKIE = {
    "User-Agent": UA["User-Agent"],
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "Referer": "https://developers.google.com/android/images",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-site",
    "Upgrade-Insecure-Requests": "1",
    "Cookie": "devsite_wall_acks=nexus-image-tos,nexus-ota-tos,watch-tos,wear-image-tos",
}

CARRIER_KEYWORDS = ("verizon", "vzw", "kddi", "softbank", "docomo", "telstra", "optus", "vodafone", "t-mobile", "at&t", "fi only")

_CUSTOM_LOGGER = None
_WEB_FORCE_DOWNLOAD = False
_WEB_NON_INTERACTIVE = False

def log(m):
    line = time.strftime("[%H:%M:%S] ") + m
    if _CUSTOM_LOGGER:
        try:
            _CUSTOM_LOGGER(line)
        except Exception:
            pass
    print(line, flush=True)

def save_manifest(manifest):
    try:
        manifest["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        mpath = os.path.join(IMG, "manifest.json")
        tmp = mpath + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        os.replace(tmp, mpath)
    except Exception as e:
        print("写 manifest.json 失败：", e)

def http_get(url, headers=UA, timeout=60):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def download_resumable(url, dest, headers=UA, retries=4, opener=None):
    """支持 HTTP Range 断点续传的下载器；若返回 HTML 拦截页则抛出异常触发降级。"""
    tmp = dest + ".part"
    open_fn = opener.open if opener else urllib.request.urlopen

    for attempt in range(1, retries + 1):
        existing = os.path.getsize(tmp) if os.path.isfile(tmp) else 0
        req_headers = dict(headers)
        if existing > 0:
            req_headers["Range"] = f"bytes={existing}-"
            log(f"断点续传 {url}（从 {existing / 1e9:.2f} GB 处继续，第{attempt}次）")
        else:
            log(f"下载 {url}" + (f"（第{attempt}次）" if attempt > 1 else ""))

        try:
            req = urllib.request.Request(url, headers=req_headers)
            with open_fn(req, timeout=120) as r:
                status = getattr(r, "status", 200)
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    raise RuntimeError("服务器返回了 HTML 页面而非二进制镜像（可能触发条款拦截）")

                # 若服务器不支持 Range 而返回 200，则从头覆盖写入
                if existing > 0 and status == 200:
                    existing = 0
                    mode = "wb"
                elif existing > 0 and status == 206:
                    mode = "ab"
                else:
                    existing = 0
                    mode = "wb"

                try:
                    rem_len = int(r.headers.get("Content-Length") or 0)
                except ValueError:
                    rem_len = 0
                total = (existing + rem_len) if rem_len else 0
                done = existing
                last = done

                with open(tmp, mode) as f:
                    while True:
                        chunk = r.read(1024 * 256)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total and done - last > total / 20:
                            last = done
                            log(f"  {done/1e9:.2f}/{total/1e9:.2f} GB ({done*100//total}%)")

            os.replace(tmp, dest)
            return dest
        except urllib.error.HTTPError as e:
            if e.code == 416 and os.path.isfile(tmp):
                # Range 越界，可能已下载完或服务端文件已变更，删掉重来
                try:
                    os.remove(tmp)
                except Exception:
                    pass
                continue
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = 10 * attempt
                log(f"  收到 HTTP {e.code}，保留已下载分片，等 {wait}s 后断点续传…")
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            if "HTML 页面" in str(e):
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
                raise
            if attempt < retries:
                wait = 5 * attempt
                log(f"  传输中断（{e}），保留已下载分片，等 {wait}s 后断点续传…")
                time.sleep(wait)
                continue
            raise
    return dest

def _build_google_opener():
    """带 CookieJar 的 opener，先访问官网页面激活动态 Cookie，再直下 dl.google.com。"""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        req = urllib.request.Request(STOCK_PAGE, headers=STOCK_COOKIE)
        with opener.open(req, timeout=30) as r:
            r.read(4096)
    except Exception:
        pass
    return opener

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()

def zip_ok(path):
    if not os.path.isfile(path) or os.path.getsize(path) < 1024:
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if not infos:
                return False
            with zf.open(infos[-1]) as f:
                f.read(64)
            return True
    except Exception:
        return False

def verify_gos_signature(zip_path, sig_path):
    if not os.path.isfile(sig_path) or not shutil.which("ssh-keygen"):
        return True, "未找到签名文件或 ssh-keygen，跳过签名验证"
    signers = os.path.join(VENDOR, "grapheneos_allowed_signers")
    with open(signers, "w", encoding="utf-8") as f:
        f.write(GOS_ALLOWED_SIGNER + "\n")
    try:
        with open(zip_path, "rb") as zf:
            proc = subprocess.run(
                [
                    "ssh-keygen", "-Y", "verify", "-f", signers,
                    "-I", "contact@grapheneos.org", "-n", "factory_images", "-s", sig_path
                ],
                stdin=zf, capture_output=True, text=True, timeout=60
            )
        if proc.returncode == 0:
            return True, "GrapheneOS 官方 Ed25519 签名验证通过"
        return False, f"官方签名验证失败：{(proc.stderr or proc.stdout).strip()}"
    except Exception as e:
        return True, f"签名验证异常（跳过）：{e}"

def backup_file(path, keep=1):
    if not os.path.exists(path):
        return None
    bak = path + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(path, bak)
    old_baks = sorted(glob.glob(path + ".bak-*"), reverse=True)
    for stale in old_baks[keep:]:
        try:
            os.remove(stale)
        except Exception:
            pass
    return bak

def ask_use_local_or_download(local_ver, latest_ver, label):
    if _WEB_NON_INTERACTIVE:
        if _WEB_FORCE_DOWNLOAD:
            log(f"  [{label}] 本地 {local_ver}，官网最新 {latest_ver}。已开启覆盖更新，自动下载最新…")
            return "d"
        log(f"  [{label}] 本地 {local_ver}，官网最新 {latest_ver}。保留现有本地镜像（如需覆盖请勾选“发现新版自动下载覆盖”）。")
        return "u"
    if "--auto" in sys.argv:
        if "--force" in sys.argv:
            log(f"  [{label}] 本地 {local_ver}，官网最新 {latest_ver}。定时覆盖模式，自动下载最新…")
            return "d"
        log(f"  [{label}] 本地 {local_ver}，官网最新 {latest_ver}。定时模式默认用本地，不下载。")
        return "u"
    try:
        ans = input(f"  [{label}] 本地是 {local_ver}，官网最新是 {latest_ver}。用本地(u) / 下最新(d)？(u/d)：").strip().lower()
    except EOFError:
        return "u"
    return "d" if ans == "d" else "u"

DEVICES_FILE = os.path.join(HERE, "devices.txt")

def read_devices():
    if not os.path.exists(DEVICES_FILE):
        with open(DEVICES_FILE, "w", encoding="utf-8") as f:
            f.write("# 每行一个你拥有的 Pixel 机型代号（# 开头为注释）。\n")
            f.write("# 写 auto 则自动枚举 GrapheneOS 官方支持的所有机型（省心，但会下很多镜像）。\n")
            f.write("lynx\n")
        log("已生成 devices.txt（默认含 lynx=Pixel 7a），可编辑增删或改为 auto。")
    out = []
    with open(DEVICES_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                code = line.lower()
                if code not in out:
                    out.append(code)
    return out

def save_devices_list(codes):
    clean = []
    for c in codes:
        c = str(c or "").strip().lower()
        if c and re.fullmatch(r"[a-z][a-z0-9]{2,15}", c) and c not in clean:
            clean.append(c)
    if not clean:
        clean = ["lynx"]
    tmp = DEVICES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# 每行一个你拥有的 Pixel 机型代号（# 开头为注释）。\n")
        f.write("# 写 auto 则自动枚举 GrapheneOS 官方支持的所有机型。\n")
        for c in clean:
            f.write(c + "\n")
    os.replace(tmp, DEVICES_FILE)
    return clean

def get_devices_state():
    codes = read_devices()
    is_auto = "auto" in codes
    explicit = [c for c in codes if c != "auto"]
    # 读取名称映射（优先 manifest.json -> device_names 内置+extra）
    names = {}
    mpath = os.path.join(IMG, "manifest.json")
    if os.path.isfile(mpath):
        try:
            with open(mpath, encoding="utf-8") as f:
                m = json.load(f)
                if isinstance(m.get("names"), dict):
                    names.update(m["names"])
        except Exception:
            pass
    if not names:
        try:
            from device_names import BUILTIN, load_extra
            names.update(BUILTIN)
            names.update(load_extra())
        except Exception:
            pass
    return {"auto": is_auto, "devices": explicit, "names": names}

def discover_graphene_devices(name_map):
    log("auto 模式：正在从 GrapheneOS 官网探测受支持机型…")
    found = []
    for code in name_map.keys():
        try:
            req = urllib.request.Request(GOS_META.format(c=code), headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            found.append(code)
            log(f"  ✓ {code} ({name_map.get(code, '')})")
        except Exception:
            pass
    if not found:
        log("  探测失败（可能断网），回退到 devices.txt 里显式写的机型。")
    return found

def update_lib(manifest):
    log("[刷机库] 检查/更新 fastboot.min.mjs…")
    data = None
    for url in LIB_URLS:
        try:
            data = http_get(url, timeout=30)
            log(f"  从 {url} 下载成功。")
            break
        except Exception as e:
            log(f"  {url} 失败：{e}")
    if data is None:
        if os.path.exists(LIB_DEST):
            log("  ℹ️ 联网失败，但 vendor/ 已有旧库，继续使用。")
        else:
            log("  ⚠️ 联网失败且 vendor/ 无库！请手动下载 fastboot.min.mjs 放进 vendor/。")
        return
    sha = hashlib.sha256(data).hexdigest()
    bak = backup_file(LIB_DEST)
    if bak:
        log(f"  已备份旧库 → {os.path.basename(bak)}")
    with open(LIB_DEST, "wb") as f:
        f.write(data)
    manifest["lib"] = {"file": "vendor/fastboot.min.mjs", "sha256": sha, "size": len(data)}
    save_manifest(manifest)
    log(f"  ✅ 已更新 vendor/fastboot.min.mjs（{len(data)} 字节）SHA-256: {sha}")

def update_graphene(codename, manifest):
    log(f"[GrapheneOS] {codename}")
    try:
        raw = http_get(GOS_META.format(c=codename)).decode("utf-8", "ignore")
    except Exception as e:
        log(f"  查版本失败：{e}（跳过，保留现有本地镜像）")
        return
    m = re.search(r"\b(\d{8,12})\b", raw)
    if not m:
        log(f"  无法从元数据解析出版本号。原始返回：{raw[:120]!r}（跳过）")
        return
    ver = m.group(1)
    fname = f"{codename}-grapheneos-factory.zip"
    dest  = os.path.join(IMG, fname)
    meta  = manifest["graphene"].get(codename, {})

    if zip_ok(dest):
        local_sha = sha256_file(dest)
        local_ver = meta.get("version") if meta.get("sha256") == local_sha else "未知(手动放入?)"
        if local_ver == ver:
            log(f"  本地已是最新 {ver}（SHA 一致），跳过下载。")
            return
        log(f"  本地有镜像：版本 {local_ver}，SHA-256 {local_sha}")
        if ask_use_local_or_download(local_ver, ver, "GrapheneOS") == "u":
            manifest["graphene"][codename] = {
                "version": local_ver,
                "file": f"images/{fname}",
                "sha256": local_sha,
                "note": ("手动放入，未验证正版" if meta.get("sha256") != local_sha else "本地旧版")
            }
            save_manifest(manifest)
            log("  已采用本地镜像。")
            return
        log("  选择下载最新。")

    log(f"  最新版本 {ver}")
    candidates = [
        (GOS_INSTALL_ZIP.format(c=codename, v=ver), GOS_INSTALL_SIG.format(c=codename, v=ver)),
        (GOS_FACTORY_ZIP.format(c=codename, v=ver), GOS_FACTORY_SIG.format(c=codename, v=ver)),
    ]
    tmp_zip = dest + ".dl.tmp"
    tmp_sig = dest + ".sig.dl.tmp"
    ok_url = None
    for url, sig_url in candidates:
        log(f"  尝试断点续传下载：{url}")
        try:
            download_resumable(url, tmp_zip)
            ok_url = url
            try:
                download_resumable(sig_url, tmp_sig, retries=2)
            except Exception as e:
                log(f"  （签名下载失败，可忽略：{e}）")
            break
        except Exception as e:
            log(f"  该命名不可用（{e}），换下一种…")

    if not ok_url:
        log("  下载失败：install/factory 两种命名都拿不到。保留旧文件。")
        return

    sig_ok, sig_msg = verify_gos_signature(tmp_zip, tmp_sig)
    if not sig_ok:
        log(f"  ⛔ {sig_msg}，已丢弃文件并保留旧镜像！")
        for p in (tmp_zip, tmp_sig):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        return
    log(f"  🔏 {sig_msg}")

    bak = backup_file(dest)
    if bak:
        log(f"  已备份旧镜像 → {os.path.basename(bak)}")
    os.replace(tmp_zip, dest)
    if os.path.exists(tmp_sig):
        os.replace(tmp_sig, dest + ".sig")

    sha = sha256_file(dest)
    log(f"  SHA-256: {sha}")
    manifest["graphene"][codename] = {"version": ver, "file": f"images/{fname}", "sha256": sha}
    save_manifest(manifest)
    log("  ✅ 更新完成并覆盖旧文件。")

HEALTH = os.path.join(HERE, "health.txt")

def write_health(ok, msgs):
    with open(HEALTH, "w", encoding="utf-8") as f:
        f.write(("状态：正常\n" if ok else "状态：⚠️ 异常，请检查\n") + time.strftime("检查时间：%Y-%m-%d %H:%M:%S\n\n"))
        for m in msgs:
            f.write(m + "\n")

def fetch_stock_table():
    msgs = []
    try:
        html = http_get(STOCK_PAGE, headers=STOCK_COOKIE, timeout=90).decode("utf-8", "ignore")
    except Exception as e:
        msgs.append(f"[原厂] ⚠️ 抓取页面失败：{e}。保留本地已有镜像/表格，不覆盖。")
        log(msgs[-1])
        return None, msgs
    # 第二数据源：从 Google 原厂镜像页标题提取 "Pixel xxx" for "codename" 并自动收录新机型
    discovered_names = {}
    for hm in re.finditer(r'["\u201c](Pixel [^"<\u201d]{1,35})["\u201d]\s+for\s+["\u201c]([a-z][a-z0-9]{3,12})["\u201d]', html, re.I):
        discovered_names[hm.group(2).lower()] = hm.group(1).strip()
    if discovered_names:
        register_discovered_names(discovered_names, logger=log)

    result = {}
    pat = re.compile(r'(https://dl\.google\.com/dl/android/aosp/([a-z0-9]+)-[^"\s<>]+-factory-[0-9a-f]+\.zip)')
    for m in pat.finditer(html):
        url, code = m.group(1), m.group(2)
        head_ctx = html[max(0, m.start() - 250): m.start()].lower()
        tail = html[m.end(): m.end() + 600]
        sm = re.search(r'\b([0-9a-f]{64})\b', tail)
        sha = sm.group(1) if sm else ""
        ver = re.search(r'-([0-9a-z.]+)-factory', url)
        is_carrier = any(k in head_ctx for k in CARRIER_KEYWORDS)
        result.setdefault(code, []).append({
            "ver": ver.group(1) if ver else "?",
            "url": url,
            "sha256": sha,
            "carrier": is_carrier,
        })

    n_dev = len(result)
    n_links = sum(len(v) for v in result.values())
    n_with_sha = sum(1 for v in result.values() for it in v if it["sha256"])
    if n_dev < 3 or n_links == 0:
        msgs.append(
            f"[原厂] ⚠️ 解析到的机型过少（机型 {n_dev}、链接 {n_links}）。"
            "很可能 Google 改版导致解析失效——请检查 update_images.py 的 fetch_stock_table 正则。"
            "（本次不覆盖旧文件，GrapheneOS 不受影响。）"
        )
        log(msgs[-1])
        if ai_assist and ai_assist.is_enabled():
            try:
                sug = ai_assist.suggest_from_html(html, logger=lambda m: (log(m), msgs.append(m)))
                if sug:
                    msgs.append("[原厂] AI 已给出建议到 ai_suggestion.json，请人工核对后手动使用。")
            except Exception as e:
                log(f"[AI 辅助] 异常：{e}（忽略）")
        return (result if result else None), msgs
    if n_with_sha < n_links:
        msgs.append(
            f"[原厂] 🔔 有 {n_links - n_with_sha}/{n_links} 个链接没配到 SHA-256，"
            "这些镜像将只显示不自动比对（页面结构可能部分变化，建议留意）。"
        )
        log(msgs[-1])
    msgs.append(f"[原厂] ✅ 解析正常：机型 {n_dev}、链接 {n_links}、带校验值 {n_with_sha}。")
    log(msgs[-1])
    return result, msgs

OVERRIDE_FILE = os.path.join(HERE, "stock_override.json")
SUGGEST_FILE  = os.path.join(HERE, "ai_suggestion.json")

def load_override():
    try:
        if os.path.exists(OVERRIDE_FILE):
            with open(OVERRIDE_FILE, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}

def apply_ai_suggestion(interactive):
    if not os.path.exists(SUGGEST_FILE):
        return
    if not interactive:
        log("[AI 建议] 检测到 ai_suggestion.json，但当前是非交互（定时）模式，暂不处理。请手动跑一次以确认。")
        return
    try:
        with open(SUGGEST_FILE, encoding="utf-8") as f:
            sug = json.load(f)
    except Exception as e:
        log(f"[AI 建议] 读取失败：{e}")
        return
    items = sug.get("items", [])
    if not items:
        log("[AI 建议] 文件里没有可用建议。")
        return
    print("\n========== AI 提出的原厂镜像建议（请人工核对！）==========")
    print("说明：认可后仅写入数据文件 stock_override.json（不改代码），")
    print("      下次下载时优先用它；下载后仍用文件实际 SHA-256 校验，AI 猜错会被拦住。\n")
    override = load_override()
    changed = False
    for it in items:
        code, url, sha, ver = it.get("codename", ""), it.get("url", ""), it.get("sha256", ""), it.get("ver", "")
        print(f"  代号 : {code}")
        print(f"  版本 : {ver}")
        print(f"  链接 : {url}")
        print(f"  SHA  : {sha or '（AI 未提供，将仅用文件实际值校验）'}")
        try:
            ans = input("  认可这条并写入吗？(y=是 / n=否)： ").strip().lower()
        except EOFError:
            ans = "n"
        if ans in ("y", "yes", "是") and code and url:
            override.setdefault(code, [])
            if not any(x.get("url") == url for x in override[code]):
                override[code].append({"ver": ver, "url": url, "sha256": sha})
            changed = True
            print("  ✅ 已记录。\n")
        else:
            print("  ⏭️ 跳过。\n")
    if changed:
        bak = backup_file(OVERRIDE_FILE)
        if bak:
            log(f"[AI 建议] 已备份旧 stock_override.json → {os.path.basename(bak)}")
        with open(OVERRIDE_FILE, "w", encoding="utf-8") as f:
            json.dump(override, f, ensure_ascii=False, indent=2)
        log("[AI 建议] 已写入 stock_override.json。下次更新会优先使用并照常规校验。")
        try:
            os.replace(SUGGEST_FILE, SUGGEST_FILE + ".done")
        except Exception:
            pass

def _downloads_dirs():
    dirs = []
    up = os.path.expanduser("~")
    for d in ["Downloads", "Download", os.path.join("OneDrive", "Downloads"), "下载"]:
        p = os.path.join(up, d)
        if os.path.isdir(p):
            dirs.append(p)
    return dirs or [os.path.join(up, "Downloads")]

def download_stock_auto_or_browser(item, fname, dest, manifest, codename):
    """优先使用带 Cookie 握手 + Range 断点续传自动下载原厂镜像；若被拦截则降级默认浏览器下载。"""
    tmp_auto = dest + ".auto.dl"
    try:
        log("  尝试全自动断点续传直下原厂镜像（带 Cookie 握手）…")
        opener = _build_google_opener()
        download_resumable(item["url"], tmp_auto, headers=STOCK_COOKIE, retries=3, opener=opener)
        sha = sha256_file(tmp_auto)
        if item.get("sha256") and sha.lower() != item["sha256"].lower():
            os.remove(tmp_auto)
            raise RuntimeError(f"SHA-256 校验不符（实际 {sha}，预期 {item['sha256']}）")
        bak = backup_file(dest)
        if bak:
            log(f"  已备份旧镜像 -> {os.path.basename(bak)}")
        os.replace(tmp_auto, dest)
        log(f"  SHA-256: {sha}  ✅ 全自动下载并校验完成！")
        manifest["stock"][codename] = {
            "ver": item["ver"],
            "url": item["url"],
            "file": f"images/{fname}",
            "sha256": sha
        }
        save_manifest(manifest)
        return
    except Exception as e:
        log(f"  自动直下未成功（{e}），降级为默认浏览器半自动下载…")

    # 降级：调用系统默认浏览器打开下载直链，并从下载文件夹核对移入
    expect_name = item["url"].rsplit("/", 1)[-1]
    guide = os.path.join(HERE, "原厂手动下载.txt")
    with open(guide, "w", encoding="utf-8") as gf:
        gf.write("原厂镜像半自动下载指引：\n\n")
        gf.write("1) 浏览器会自动打开下载直链（没弹就手动打开下面链接）：\n   " + item["url"] + "\n\n")
        gf.write("2) 等它下载完成（文件名应为 " + expect_name + "）。\n\n")
        gf.write("3) 回到脚本窗口按回车，脚本会自动找到它、改名为 " + fname + "、移入 images/ 并校验。\n")
        if item.get("sha256"):
            gf.write("\n官网 SHA-256：\n   " + item["sha256"] + "\n")
    try:
        import webbrowser
        webbrowser.open(item["url"])
        log("  已用默认浏览器打开下载直链。")
    except Exception:
        pass

    if "--auto" in sys.argv or _WEB_NON_INTERACTIVE:
        log("  （非交互模式：跳过浏览器手动下载提示，若需手动下载可查看 原厂手动下载.txt。）")
        return

    for _ in range(3):
        try:
            input("  >> 下载完成后按回车继续（直接回车=已下好；输入 s 回车=跳过）：")
        except EOFError:
            return
        found = None
        for d in _downloads_dirs():
            cand = os.path.join(d, expect_name)
            if os.path.isfile(cand):
                found = cand
                break
        if not found:
            log(f"  在下载文件夹没找到 {expect_name}。请确认已下完；再按回车重试，或输入 s 跳过。")
            try:
                ans = input("  重试(回车) / 跳过(s)：").strip().lower()
                if ans == "s":
                    return
            except EOFError:
                return
            continue
        log(f"  找到：{found}，先校验源文件 SHA-256…")
        sha = sha256_file(found)
        if item.get("sha256") and sha.lower() != item["sha256"].lower():
            log(f"  ⛔ SHA-256 与官网不符，跳过无效拷贝。\n    实际 {sha}\n    官网 {item['sha256']}")
            return
        shutil.copy2(found, dest + ".part")
        bak = backup_file(dest)
        if bak:
            log(f"  已备份旧镜像 -> {os.path.basename(bak)}")
        os.replace(dest + ".part", dest)
        log(f"  SHA-256: {sha}  ✅ 已改名移入 images/ 并校验。")
        manifest["stock"][codename] = {
            "ver": item["ver"],
            "url": item["url"],
            "file": f"images/{fname}",
            "sha256": sha
        }
        save_manifest(manifest)
        return
    log("  多次未找到文件，已放弃原厂（可稍后手动放入 images/）。")

def update_stock(codename, table, manifest):
    log(f"[原厂] {codename}")
    override = load_override()
    ov = override.get(codename)
    if ov:
        entries = ov
        log(f"  使用人工认可的 stock_override.json 条目（{len(ov)} 条）。")
    elif table and codename in table:
        entries = table[codename]
    else:
        log("  表格中未找到该机型（可能 Google 改版或无此机型），跳过。")
        return
    tbl_path = os.path.join(IMG, f"{codename}-stock-table.json")
    with open(tbl_path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    os.replace(tbl_path + ".tmp", tbl_path)

    global_entries = [e for e in entries if not e.get("carrier")]
    item = (global_entries[-1] if global_entries else entries[-1])
    fname = f"{codename}-stock-factory.zip"
    dest  = os.path.join(IMG, fname)
    meta  = manifest["stock"].get(codename, {})

    if zip_ok(dest):
        local_sha = sha256_file(dest)
        is_latest = (meta.get("url") == item["url"]) and (meta.get("sha256") == local_sha)
        local_ver = meta.get("ver") if meta.get("sha256") == local_sha else "未知(手动放入?)"
        if is_latest:
            log(f"  本地已是最新 {item['ver']}（SHA 一致），跳过。")
            return
        log(f"  本地有原厂镜像：{local_ver}，SHA-256 {local_sha}")
        if ask_use_local_or_download(local_ver, item["ver"], "原厂") == "u":
            kept_url = meta.get("url", "") if local_ver != "未知(手动放入?)" else ""
            manifest["stock"][codename] = {
                "ver": local_ver,
                "url": kept_url,
                "file": f"images/{fname}",
                "sha256": local_sha,
                "note": "本地旧版/手动放入，非最新"
            }
            save_manifest(manifest)
            log("  已采用本地原厂镜像（保留真实版本记录）。")
            return
        log("  选择下载最新。")
    download_stock_auto_or_browser(item, fname, dest, manifest, codename)

def run_update_from_web(push, force_download=False):
    """供 server.py 后台线程调用，实时把更新日志推送到网页端。"""
    global _CUSTOM_LOGGER, _WEB_FORCE_DOWNLOAD, _WEB_NON_INTERACTIVE
    _CUSTOM_LOGGER = lambda msg: push(msg)
    _WEB_FORCE_DOWNLOAD = bool(force_download)
    _WEB_NON_INTERACTIVE = True
    try:
        main(interactive_override=False)
    finally:
        _CUSTOM_LOGGER = None
        _WEB_FORCE_DOWNLOAD = False
        _WEB_NON_INTERACTIVE = False

def main(interactive_override=None):
    mpath = os.path.join(IMG, "manifest.json")
    manifest = {"graphene": {}, "stock": {}, "updated": ""}
    if os.path.exists(mpath):
        try:
            with open(mpath, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    manifest = loaded
        except Exception:
            pass
    manifest.setdefault("graphene", {})
    manifest.setdefault("stock", {})

    interactive = ("--auto" not in sys.argv) if interactive_override is None else bool(interactive_override)
    health_msgs = []
    name_map = build_name_map(logger=lambda m: (log(m), health_msgs.append(m)), interactive=interactive)
    manifest["names"] = name_map

    devices = read_devices()
    if any(d == "auto" for d in devices):
        auto = discover_graphene_devices(name_map)
        explicit = [d for d in devices if d != "auto"]
        devices = sorted(set(auto) | set(explicit))
        if not devices:
            log("auto 探测为空且无显式机型，默认只处理 lynx。")
            devices = ["lynx"]
    log("要更新的机型：" + ", ".join(f"{c}({name_map.get(c, '?')})" for c in devices))
    update_lib(manifest)
    for c in devices:
        update_graphene(c, manifest)
    table, stock_msgs = fetch_stock_table()
    health_msgs += stock_msgs
    apply_ai_suggestion(interactive)
    for c in devices:
        update_stock(c, table, manifest)

    ok = not any("⚠️" in m for m in health_msgs)
    write_health(ok, health_msgs)
    if not ok:
        log("⚠️ 本次有异常，详情已写入 health.txt，请查看。")

    save_manifest(manifest)
    log("已写 images/manifest.json。全部完成。")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("已中断。")
    if "--auto" not in sys.argv and sys.stdin and sys.stdin.isatty():
        input("\n按回车键关闭…")
