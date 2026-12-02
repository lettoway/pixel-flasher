#!/bin/bash
# 内网 Pixel 刷机台 - 本地服务器（Mac / Linux）
cd "$(dirname "$0")"
echo "============================================"
echo "  内网 Pixel 刷机台 - 本地服务器"
echo "============================================"
echo ""
echo "启动后请勿关闭本窗口。"
echo "然后用 Chrome / Edge 打开：  http://localhost:8000"
echo "（按 Ctrl+C 停止服务器）"
echo ""

if command -v python3 >/dev/null 2>&1; then
  python3 -m http.server 8000
elif command -v python >/dev/null 2>&1; then
  python -m http.server 8000
elif command -v npx >/dev/null 2>&1; then
  npx serve -l 8000
else
  echo "未检测到 Python 或 Node。请先安装 Python3，然后重试。"
  read -n 1 -s -r -p "按任意键关闭"
fi
