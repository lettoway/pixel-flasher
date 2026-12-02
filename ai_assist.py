#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  ai_assist.py —— 【可选】AI 辅助解析，仅在原厂表格解析失效时启用
# =======================================================================

import os, json, re, urllib.request, urllib.error

from paths import APP_DIR as HERE
SUGGEST_FILE = os.path.join(HERE, "ai_suggestion.json")

AI_CONFIG = {
    "enabled": False,
    "endpoint": "https://openrouter.ai/api/v1/chat/completions",
    "api_key": "",
    "model": "anthropic/claude-opus-4.8",
    "timeout": 90,
    "referer": "http://localhost",
    "title": "pixel-flasher",
}

PROMPT = (
    "你是一个只做信息提取的助手。下面是 Google Pixel factory 镜像下载页的 HTML 片段。"
    "请只提取形如 https://dl.google.com/dl/android/aosp/<代号>-<版本>-factory-<哈希>.zip "
    "的下载链接，以及每个链接紧邻的 64 位十六进制 SHA-256 校验值。"
    "严禁编造或猜测不存在的链接或校验值；找不到就返回空数组。"
    "只输出 JSON：{\"items\":[{\"codename\":\"\",\"ver\":\"\",\"url\":\"\",\"sha256\":\"\"}]}"
)

def is_enabled():
    return bool(AI_CONFIG.get("enabled") and AI_CONFIG.get("endpoint"))

def _extract_relevant_html(html, max_len=100000):
    cleaned = re.sub(r'<(script|style|svg|head)\b[^>]*>.*?</\1>', '', html, flags=re.I | re.S)
    cleaned = re.sub(r'<!--.*?-->', '', cleaned, flags=re.S)
    matches = [m.start() for m in re.finditer(r'dl\.google\.com/dl/android/aosp/', cleaned)]
    if matches:
        spans = []
        for pos in matches:
            start = max(0, pos - 400)
            end = min(len(cleaned), pos + 650)
            if spans and start <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(spans[-1][1], end))
            else:
                spans.append((start, end))
        text = "\n".join(cleaned[s:e] for s, e in spans)
        return text[:max_len]
    return cleaned[:max_len]

def _parse_json_content(content):
    s = (content or "").strip()
    fence = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', s, re.S)
    if fence:
        return json.loads(fence.group(1))
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r'\{.*\}', s, re.S)
        if not m:
            raise
        return json.loads(m.group(0))

def _post_json(url, payload, headers, timeout):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))

def suggest_from_html(html, logger=print):
    if not is_enabled():
        return None
    logger("[AI 辅助] 常规解析失效，调用 AI 仅做【提取建议】（不会自动下载/采用）…")
    snippet = _extract_relevant_html(html)
    headers = {"Content-Type": "application/json"}
    api_key = (AI_CONFIG.get("api_key") or os.environ.get("OPENROUTER_API_KEY") or os.environ.get("AI_API_KEY") or "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    if AI_CONFIG.get("referer"):
        headers["HTTP-Referer"] = AI_CONFIG["referer"]
    if AI_CONFIG.get("title"):
        headers["X-Title"] = AI_CONFIG["title"]
    payload = {
        "model": AI_CONFIG.get("model", ""),
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": snippet},
        ],
        "temperature": 0,
    }
    try:
        resp = _post_json(AI_CONFIG["endpoint"], payload, headers, AI_CONFIG["timeout"])
        choices = resp.get("choices") or []
        content = choices[0]["message"]["content"] if choices else ""
    except urllib.error.HTTPError as e:
        logger(f"[AI 辅助] HTTP 错误 {e.code}：{e.reason}（忽略，不影响其余流程）")
        return None
    except Exception as e:
        logger(f"[AI 辅助] 调用失败：{e}（忽略，不影响其余流程）")
        return None

    try:
        obj = _parse_json_content(content)
        items = obj.get("items", []) if isinstance(obj, dict) else []
        if not isinstance(items, list):
            items = []
    except Exception:
        logger("[AI 辅助] 模型返回无法解析为 JSON，已忽略。")
        return None

    safe = []
    seen_urls = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        sha = str(it.get("sha256") or "").strip().lower()
        if url in seen_urls:
            continue
        if re.match(r'^https://dl\.google\.com/dl/android/aosp/[a-z0-9]+-[^"\s<>]+-factory-[0-9a-f]+\.zip$', url):
            if sha and not re.match(r'^[0-9a-f]{64}$', sha):
                sha = ""
            seen_urls.add(url)
            safe.append({
                "codename": str(it.get("codename") or "").strip(),
                "ver": str(it.get("ver") or "").strip(),
                "url": url,
                "sha256": sha,
            })

    tmp_file = SUGGEST_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump({
            "note": "⚠️ 这是 AI 建议，未自动采用。请人工核对 URL 与官网一致后再使用；下载后仍会用文件实际 SHA-256 校验。",
            "items": safe
        }, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, SUGGEST_FILE)
    logger(f"[AI 辅助] 已写 ai_suggestion.json（{len(safe)} 条建议），请【人工核对】后再使用，绝不自动下载。")
    return safe
