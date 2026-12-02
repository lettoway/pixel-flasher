#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  paths.py —— 统一路径解析（兼容源码运行与 PyInstaller 单文件 .exe 打包）
#
#  - BUNDLE_DIR: 只读内置前端静态资源目录（index.html, app.js, style.css 等）
#  - APP_DIR:    外部持久化数据目录（.exe 同级目录，存放 images/, vendor/, 配置）
# =======================================================================

import os, sys

IS_FROZEN = bool(getattr(sys, "frozen", False))
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))

BUNDLE_DIR = getattr(sys, "_MEIPASS", _THIS_DIR)
APP_DIR = os.path.dirname(os.path.abspath(sys.executable)) if IS_FROZEN else _THIS_DIR

IMG_DIR = os.path.join(APP_DIR, "images")
VENDOR_DIR = os.path.join(APP_DIR, "vendor")
PT_DIR = os.path.join(VENDOR_DIR, "platform-tools")

def resolve_read_file(rel_path):
    """优先读取外部 APP_DIR 下的覆盖文件（如用户自定义 settings.json），否则回退内部 BUNDLE_DIR。"""
    ext_path = os.path.join(APP_DIR, *rel_path.split("/"))
    if os.path.isfile(ext_path):
        return ext_path
    int_path = os.path.join(BUNDLE_DIR, *rel_path.split("/"))
    if os.path.isfile(int_path):
        return int_path
    return ext_path
