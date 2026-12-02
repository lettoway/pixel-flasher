#!/bin/bash
# 内网 Pixel 刷机台 - 总控制台（Mac / Linux）
cd "$(dirname "$0")"
PY=python3; command -v python3 >/dev/null 2>&1 || PY=python
mkdir -p vendor images   # 自动确保子目录存在

menu(){
cat <<EOF

============================================================
           内网 Pixel 刷机台  ·  总控制台
============================================================

  1. 一键开始（更新镜像 → 启动服务器，然后手动打开 http://localhost:8000）
  2. 只更新本地镜像（会问 AI建议/新机型 的 是/否）
  3. 只启动刷机网页服务器
  4. 设置定时自动更新（cron，自行参考使用说明）
  0. 退出

EOF
read -p "请输入编号后回车： " c
case "$c" in
  1) "$PY" update_images.py; echo "请用浏览器打开 http://localhost:8000"; "$PY" server.py ;;
  2) "$PY" update_images.py ;;
  3) echo "请用浏览器打开 http://localhost:8000"; "$PY" server.py ;;
  4) echo "Linux/Mac 请用 crontab 定时运行： $PY $(pwd)/update_images.py --auto" ;;
  0) exit 0 ;;
esac
}
while true; do menu; done
