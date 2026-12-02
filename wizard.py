#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  wizard.py —— 命令行刷机向导（独立入口，不碰浏览器/不占用 server）
#
#  双击「向导.bat」运行。它自己在 cmd 里跑交互菜单，复用 flash_stock.py
#  里已实机验证成功的刷机逻辑：刷 GrapheneOS / 刷原厂 / 验证系统 / 解锁 / 上锁。
#  启动时自动检测设备状态（fastboot 或 adb）。
#
#  注意：向导调用 fastboot 独占设备，运行期间不要同时在网页里操作设备。
# =======================================================================
import os, sys, glob, re

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import flash_stock as FS
except Exception as e:
    print("加载 flash_stock.py 失败：", e)
    input("按回车退出…"); sys.exit(1)

def say(m, **kw):          # 给 flash_stock 的 push 回调：直接打印
    print(m, flush=True)

def hr(): print("="*60)

def detect():
    """检测设备状态：fastboot 模式 / adb(系统内) / 未连接。返回描述字典。"""
    info = {"mode":"none", "product":None, "unlocked":None, "userspace":None}
    fb = FS.fastboot_path()
    if not fb:
        return info
    # 先看 fastboot
    try:
        import subprocess
        r = subprocess.run([fb,"devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        if "fastboot" in (r.stdout or ""):
            info["mode"] = "fastboot"
            try: info["product"] = FS.getvar(fb, "product", lambda *a,**k:None)
            except Exception: pass
            try: info["unlocked"] = FS.getvar(fb, "unlocked", lambda *a,**k:None)
            except Exception: pass
            try: info["userspace"] = FS.getvar(fb, "is-userspace", lambda *a,**k:None)
            except Exception: pass
            return info
    except Exception: pass
    # 再看 adb（系统内）
    adb = FS.adb_path()
    if adb:
        try:
            import subprocess
            r = subprocess.run([adb,"devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            if any(ln.strip().endswith("\tdevice") for ln in (r.stdout or "").splitlines()):
                info["mode"] = "adb"
                return info
            if "unauthorized" in (r.stdout or "").lower():
                info["mode"] = "adb-unauth"
                return info
        except Exception: pass
    return info

def show_status():
    print("正在检测设备…")
    d = detect()
    if d["mode"]=="fastboot":
        us = "fastbootd" if d.get("userspace")=="yes" else "bootloader"
        lk = {"yes":"已解锁","no":"未解锁"}.get(d.get("unlocked"), d.get("unlocked") or "?")
        print(f"✅ 设备在 Fastboot（{us}）模式；机型 {d.get('product')}；{lk}")
    elif d["mode"]=="adb":
        print("✅ 设备已进系统（adb 可用）。如需刷机/上锁，请让手机进 Fastboot 模式。")
    elif d["mode"]=="adb-unauth":
        print("⚠️ 检测到设备但 adb 未授权。请在手机上点『允许 USB 调试』。")
    else:
        print("⚠️ 未检测到设备。请：①Fastboot 模式插线（刷机/解锁/上锁），或 ②系统内开 USB 调试（验证系统）。")
    return d

def confirm(msg):
    try: return input(msg+" (y/n)：").strip().lower() in ("y","yes","是")
    except EOFError: return False

def do_flash(osname):
    label = "GrapheneOS" if osname=="grapheneos" else "原厂"
    pat = "*grapheneos*.zip" if osname=="grapheneos" else "*stock*.zip"
    zips = glob.glob(os.path.join(HERE,"images",pat))
    if not zips:
        print(f"images/ 里没有 {label} 镜像（{pat}）。请先放入或用 update.bat 下载。"); return
    print(f"将刷入 {label}：{os.path.basename(zips[0])}")
    print("★ 会清空手机全部数据！刷写中不要拔线/断电。")
    if not confirm("确定开始刷机吗？"): print("已取消。"); return
    try:
        FS.flash_stock_main({"os":osname, "wipe":True}, say)
        print("\n★ 刷机结束。请在手机上选 Start 重启，【完整进系统一次】（首次开机很慢，耐心等）。")
    except Exception as e:
        print("❌ 刷机失败：", e)

def do_unlock():
    fb = FS.ensure_fastboot(say)
    print("将发送 flashing unlock。看手机屏幕：音量键选 Unlock、电源键确认。")
    print("★ 解锁会清空数据，且确认后设备会自动重启退出 Fastboot（正常）。")
    if not confirm("确定解锁吗？"): print("已取消。"); return
    try:
        FS.run_fb(fb, ["flashing","unlock"], say, timeout=120)
        print("命令已发送。请在手机上确认。")
    except Exception as e:
        print("解锁返回：", e)

def do_verify():
    try:
        FS.verify_system(say)
    except Exception as e:
        print("❌ 验证失败：", e)
        print("请确认：①手机已进系统；②开了 USB 调试；③插线后手机点了允许。")

def do_lock():
    print("—— 上锁前检查 ——")
    print("上锁有变砖风险，务必满足：")
    print("  1) 刚才刷完已经【完整进系统启动过一次】（清 eio）。")
    print("  2) 回原厂上锁：刷原厂时已自动擦 avb_custom_key（本工具已处理）。")
    print("  3) 若之前反复刷失败过：建议先刷原厂开机清 eio，再刷目标系统开机，再上锁。")
    if not confirm("你确认【系统已成功启动过一次】、可以上锁了吗？"): print("已取消（请先验证系统能开机）。"); return
    fb = FS.ensure_fastboot(say)
    print("将发送 flashing lock。看手机屏幕：音量键选 Lock、电源键确认。★ 再次清空数据。")
    if not confirm("最终确认上锁？"): print("已取消。"); return
    try:
        FS.run_fb(fb, ["flashing","lock"], say, timeout=120)
        print("命令已发送。请在手机上确认。上锁后：green=原厂正常 / yellow=GrapheneOS正常 / red=corrupt(需解锁重刷)。")
    except Exception as e:
        print("上锁返回：", e)

def main():
    while True:
        hr(); print("        Pixel 刷机向导（命令行）"); hr()
        d = show_status()
        print()
        print("  1. 刷 GrapheneOS")
        print("  2. 刷 原厂 Android")
        print("  3. 验证系统（读版本，上锁前用）")
        print("  4. 解锁 Bootloader")
        print("  5. 重新上锁（会先检查前提）")
        print("  6. 重新检测设备")
        print("  0. 退出")
        try: c = input("请选择：").strip()
        except EOFError: break
        print()
        if c=="1": do_flash("grapheneos")
        elif c=="2": do_flash("stock")
        elif c=="3": do_verify()
        elif c=="4": do_unlock()
        elif c=="5": do_lock()
        elif c=="6": continue
        elif c=="0": break
        else: print("无效选择。")
        print(); input("按回车返回菜单…")

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: print("\n已退出。")
