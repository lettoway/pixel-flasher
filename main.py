#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =======================================================================
#  main.py —— PixelFlasher 统一入口（支持打包为独立单文件 PixelFlasher.exe）
# =======================================================================

import os, sys, re, json, subprocess
from paths import APP_DIR, IS_FROZEN

VERSION = "4.2.0"
TASK_NAME = "PixelFlasher_UpdateImages"
SCHEDULE_CFG_FILE = os.path.join(APP_DIR, "schedule.json")

VALID_DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
DAY_LABELS = {"MON": "周一", "TUE": "周二", "WED": "周三", "THU": "周四", "FRI": "周五", "SAT": "周六", "SUN": "周日"}

def _load_schedule_cfg():
    default_cfg = {"enabled": False, "freq": "WEEKLY", "day": "SUN", "time": "03:00", "force": False}
    try:
        if os.path.isfile(SCHEDULE_CFG_FILE):
            with open(SCHEDULE_CFG_FILE, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    default_cfg.update(data)
    except Exception:
        pass
    return default_cfg

def _save_schedule_cfg(cfg):
    tmp = SCHEDULE_CFG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SCHEDULE_CFG_FILE)

def get_schedule_target_cmd(force=False):
    extra_flag = " --force" if force else ""
    if IS_FROZEN:
        return f'"{sys.executable}" --update --auto{extra_flag}'
    script = os.path.join(APP_DIR, "main.py")
    return f'"{sys.executable}" "{script}" --update --auto{extra_flag}'

def _validate_schedule_params(freq, day, time_str):
    freq = str(freq or "WEEKLY").upper().strip()
    if freq not in ("WEEKLY", "DAILY", "ONLOGON"):
        raise ValueError("不支持的周期类型，仅支持 WEEKLY / DAILY / ONLOGON")
    day = str(day or "SUN").upper().strip()
    if day not in VALID_DAYS:
        raise ValueError("无效的星期参数，仅支持 MON~SUN")
    time_str = str(time_str or "03:00").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time_str):
        raise ValueError("时间格式必须为 24 小时制 HH:MM（例如 03:00 或 18:30）")
    return freq, day, time_str

def _query_next_run():
    """从 Windows schtasks /Query /FO LIST 中解析下次运行时间（支持中英文系统输出）。"""
    if sys.platform != "win32":
        return False, ""
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"], capture_output=True, text=True)
    if r.returncode != 0:
        return False, ""
    out = r.stdout or ""
    next_run = ""
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kl = k.strip().lower()
            if "next run time" in kl or "下次运行时间" in k:
                next_run = v.strip()
                break
    return True, next_run

def manage_schedule_api(subcmd, freq="WEEKLY", day="SUN", time_str="03:00", force=False):
    """供网页前端和命令行共用的计划任务管理接口，返回 dict。"""
    cfg = _load_schedule_cfg()
    if sys.platform != "win32":
        return {
            "ok": False, "enabled": False, "config": cfg, "nextRun": "",
            "message": "Windows 任务计划仅支持 Windows 系统；Linux/macOS 请使用 crontab 定时执行 --update --auto。"
        }

    if subcmd == "create":
        try:
            freq, day, time_str = _validate_schedule_params(freq, day, time_str)
        except ValueError as e:
            return {"ok": False, "enabled": cfg.get("enabled", False), "config": cfg, "nextRun": "", "message": str(e)}

        force = bool(force)
        target_cmd = get_schedule_target_cmd(force=force)
        cmd = ["schtasks", "/Create", "/TN", TASK_NAME, "/SC", freq]
        if freq == "WEEKLY":
            cmd += ["/D", day, "/ST", time_str]
            desc = f"每{DAY_LABELS.get(day, day)} {time_str}"
        elif freq == "DAILY":
            cmd += ["/ST", time_str]
            desc = f"每天 {time_str}"
        else:  # ONLOGON
            cmd += ["/DELAY", "0001:00"]
            desc = "每次登录系统后（延迟 1 分钟）"
        cmd += ["/TR", target_cmd, "/F"]

        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            cfg = {"enabled": True, "freq": freq, "day": day, "time": time_str, "force": force}
            _save_schedule_cfg(cfg)
            _, next_run = _query_next_run()
            mode_txt = "发现新版自动覆盖" if force else "保守模式（仅补齐缺失）"
            nr_txt = f" · 下次运行：{next_run}" if next_run else ""
            return {
                "ok": True, "enabled": True, "config": cfg, "nextRun": next_run,
                "message": f"已开启（{desc} · {mode_txt}{nr_txt}）"
            }
        err = (r.stderr or r.stdout).strip()
        return {
            "ok": False, "enabled": cfg.get("enabled", False), "config": cfg, "nextRun": "",
            "message": f"创建计划任务失败（若提示拒绝访问，请右键以管理员身份运行一次）：{err}"
        }

    elif subcmd == "remove":
        r = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True)
        msg = (r.stderr or r.stdout).strip()
        if r.returncode == 0 or "不存在" in msg or "cannot find" in msg.lower():
            cfg["enabled"] = False
            _save_schedule_cfg(cfg)
            return {"ok": True, "enabled": False, "config": cfg, "nextRun": "", "message": "已关闭并移除自动更新计划任务。"}
        return {"ok": False, "enabled": cfg.get("enabled", False), "config": cfg, "nextRun": "", "message": f"删除失败：{msg}"}

    else:
        exists, next_run = _query_next_run()
        if exists != cfg.get("enabled"):
            cfg["enabled"] = exists
            _save_schedule_cfg(cfg)
        if exists:
            f_val = cfg.get("freq", "WEEKLY")
            d_val = cfg.get("day", "SUN")
            t_val = cfg.get("time", "03:00")
            if f_val == "WEEKLY":
                desc = f"每{DAY_LABELS.get(d_val, d_val)} {t_val}"
            elif f_val == "DAILY":
                desc = f"每天 {t_val}"
            else:
                desc = "每次登录系统后"
            mode_txt = "自动覆盖新版" if cfg.get("force") else "保守检查"
            nr_txt = f" · 下次运行：{next_run}" if next_run else ""
            return {"ok": True, "enabled": True, "config": cfg, "nextRun": next_run, "message": f"已开启（{desc} · {mode_txt}{nr_txt}）"}
        return {"ok": True, "enabled": False, "config": cfg, "nextRun": "", "message": "未开启（仅手动点击更新）"}

def _parse_flag_val(args, flag, default=""):
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
            return args[idx + 1]
    return default

def _manage_schedule(args):
    subcmd = ""
    if "--schedule" in args:
        idx = args.index("--schedule")
        if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
            subcmd = args[idx + 1]
    freq = _parse_flag_val(args, "--freq", "WEEKLY")
    day = _parse_flag_val(args, "--day", "SUN")
    time_str = _parse_flag_val(args, "--time", "03:00")
    force = ("--force" in args)

    if not subcmd:
        print("============================================")
        print("  PixelFlasher 自动更新计划任务管理")
        print("============================================")
        print("1 = 创建/更新任务（默认每周日 03:00）")
        print("2 = 创建/更新任务（每天自定义时间）")
        print("3 = 创建/更新任务（每次登录系统时自动检查）")
        print("4 = 删除计划任务")
        print("5 = 查询当前任务状态")
        choice = input("请选择 (1-5)：").strip()
        if choice == "1":
            subcmd, freq = "create", "WEEKLY"
            t_in = input("请输入运行时间 HH:MM（直接回车默认 03:00）：").strip()
            if t_in:
                time_str = t_in
        elif choice == "2":
            subcmd, freq = "create", "DAILY"
            t_in = input("请输入每天运行时间 HH:MM（如 18:30）：").strip() or "18:30"
            time_str = t_in
        elif choice == "3":
            subcmd, freq = "create", "ONLOGON"
        elif choice == "4":
            subcmd = "remove"
        else:
            subcmd = "status"

    res = manage_schedule_api(subcmd, freq=freq, day=day, time_str=time_str, force=force)
    print(("[OK] " if res["ok"] else "[FAIL] ") + res["message"])

def _print_help():
    print(f"""PixelFlasher v{VERSION} —— 内网 Pixel 双向刷机台

用法：
  PixelFlasher.exe [选项]

选项：
  (无参数)                  启动本地刷机服务并自动打开独立浏览器应用窗口
  --no-browser              仅启动后台服务，不自动打开浏览器
  --no-auto-exit            关闭页面后保持后台服务常驻，不自动退出
  --update [--auto] [--force] 检查并更新本地 GrapheneOS / 原厂镜像及 platform-tools
  --schedule [create|remove|status] [--freq WEEKLY|DAILY|ONLOGON] [--day SUN] [--time 03:00] [--force]
  --names                   更新并显示 Pixel 机型代号字典
  --version                 显示版本号
  --help                    显示本帮助信息
""")

def main():
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        _print_help()
        return
    if "--version" in args or "-v" in args:
        print(f"PixelFlasher v{VERSION}")
        return
    if "--update" in args:
        import update_images
        try:
            update_images.main()
        except KeyboardInterrupt:
            print("已中断。")
        if "--auto" not in args and sys.stdin and sys.stdin.isatty():
            input("\n按回车键关闭…")
        return
    if "--schedule" in args:
        _manage_schedule(args)
        if sys.stdin and sys.stdin.isatty():
            input("\n按回车键关闭…")
        return
    if "--names" in args:
        import device_names
        m = device_names.build_name_map(interactive=False)
        print(f"\n共 {len(m)} 个机型映射：")
        for c, n in sorted(m.items(), key=lambda x: x[1]):
            print(f"  {c:12s} = {n}")
        return

    import server
    server.main(args)

if __name__ == "__main__":
    main()
