#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  device_names.py —— 机型代号→名称 字典 + 自动检查更新（分层信任）
# =======================================================================

import re, os, json, urllib.request

from paths import APP_DIR as HERE
EXTRA_FILE = os.path.join(HERE, "device_names_extra.json")
AOSP_URL = "https://source.android.com/docs/setup/reference/build-numbers"
UA = {"User-Agent": "Mozilla/5.0 (pixel-flasher)"}

BUILTIN = {
    "oriole": "Pixel 6", "raven": "Pixel 6 Pro", "bluejay": "Pixel 6a",
    "panther": "Pixel 7", "cheetah": "Pixel 7 Pro", "lynx": "Pixel 7a",
    "tangorpro": "Pixel Tablet", "felix": "Pixel Fold",
    "shiba": "Pixel 8", "husky": "Pixel 8 Pro", "akita": "Pixel 8a",
    "tokay": "Pixel 9", "caiman": "Pixel 9 Pro", "komodo": "Pixel 9 Pro XL",
    "comet": "Pixel 9 Pro Fold", "tegu": "Pixel 9a",
    "frankel": "Pixel 10", "blazer": "Pixel 10 Pro",
    "mustang": "Pixel 10 Pro XL", "rango": "Pixel 10 Pro Fold",
}

STOPWORDS = {
    "android", "pixel", "google", "build", "table", "tbody", "thead", "device",
    "devices", "version", "release", "security", "patch", "factory", "image",
    "images", "codename", "branch", "label", "notes", "supported", "latest"
}

def _log(m):
    print(m, flush=True)

def load_extra():
    try:
        if os.path.exists(EXTRA_FILE):
            with open(EXTRA_FILE, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}

def save_extra(extra):
    try:
        tmp = EXTRA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(extra, f, ensure_ascii=False, indent=2)
        os.replace(tmp, EXTRA_FILE)
        return True
    except Exception as e:
        _log(f"[机型字典] 写入 device_names_extra.json 失败：{e}")
        return False

def _valid_codename(code):
    return bool(re.fullmatch(r"[a-z][a-z0-9]{3,12}", code)) and code not in STOPWORDS

def fetch_aosp(logger=_log):
    try:
        req = urllib.request.Request(AOSP_URL, headers=UA)
        with urllib.request.urlopen(req, timeout=60) as resp:
            html = resp.read().decode("utf-8", "ignore")
    except Exception as e:
        logger(f"[机型字典] ⚠️ 无法连接官方 AOSP 页（{e}），跳过在线更新，改用内置表。")
        return {}, False
    out = {}
    for m in re.finditer(
        r'>(Pixel [^<]{1,30})<(?:[^<]|<(?!/?t[dh]\b))*?</t[dh]>\s*<t[dh][^>]*>(?:\s*<[^>]+>)*\s*([a-z][a-z0-9]{3,12})\b',
        html
    ):
        code = m.group(2).strip()
        if _valid_codename(code):
            out[code] = m.group(1).strip()
    if len(out) < 3:
        for m in re.finditer(r'>(Pixel [^<]{1,30})<.{0,200}?>([a-z][a-z0-9]{3,12})<', html, re.S):
            code = m.group(2).strip()
            if _valid_codename(code):
                out.setdefault(code, m.group(1).strip())
    if len(out) < 3:
        logger("[机型字典] ⚠️ 官方页结构疑似改版，未能解析出足够机型，改用内置表（请提醒维护者检查 device_names.py）。")
        return {}, False
    return out, True

def build_name_map(logger=_log, interactive=False):
    extra = load_extra()
    names = dict(BUILTIN)
    names.update(extra)
    aosp, ok = fetch_aosp(logger)
    if ok:
        known = set(BUILTIN) | set(extra)
        new_codes = [c for c in aosp if c not in known and aosp[c]]
        if new_codes:
            logger(f"[机型字典] 自动收录官方表新增的 {len(new_codes)} 个机型（仅用于显示名）：")
            for c in new_codes:
                extra[c] = aosp[c]
                logger(f"           + {c} = {aosp[c]}")
            save_extra(extra)
            names.update(extra)
        names.update({k: v for k, v in aosp.items() if v})
    return {k: v for k, v in names.items() if v}


def register_discovered_names(pairs, logger=_log):
    """把从原厂镜像页等第二数据源发现的 {codename: name} 合并写入 device_names_extra.json。"""
    if not isinstance(pairs, dict) or not pairs:
        return 0
    extra = load_extra()
    added = 0
    for code, name in pairs.items():
        code = str(code or "").strip().lower()
        name = str(name or "").strip()
        if _valid_codename(code) and name and code not in BUILTIN and extra.get(code) != name:
            extra[code] = name
            added += 1
            if logger:
                logger(f"[机型字典] 第二数据源自动收录：{code} = {name}")
    if added:
        save_extra(extra)
    return added

if __name__ == "__main__":
    m = build_name_map(interactive=False)
    print(f"\n共 {len(m)} 个机型映射：")
    for c, n in sorted(m.items(), key=lambda x: x[1]):
        print(f"  {c:12s} = {n}")
