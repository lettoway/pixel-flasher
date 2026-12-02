# 📱 Pixel Flasher（内网 Pixel 双向刷机台 · 独立 EXE 版）

面向 Google Pixel 设备的本地双引擎刷机工作台，支持打包为**零依赖单文件 `PixelFlasher.exe`**，在未安装 Python 的 Windows 电脑上双击即用。

## 核心特性

* **单文件多模式可执行程序（`PixelFlasher.exe`）**：
  * **双击 `PixelFlasher.exe`**：启动本地刷机服务并自动以 Edge / Chrome 独立应用窗口（`--app=`）打开刷机台（完整保留浏览器 WebUSB 能力），关闭窗口 45 秒后自动安全退出后台进程。
  * **`PixelFlasher.exe --update [--auto]`**：内置镜像仓库更新器，支持 HTTP Range 断点续传与 OpenSSH Ed25519 官方签名验证。
  * **`PixelFlasher.exe --schedule`**：直接注册 Windows 每周日 03:00 自动更新计划任务，不再依赖外部 `.py` 或 `.bat` 脚本。
* **双引擎 & 多重防变砖门禁**：
  * 浏览器端 WebUSB 负责快速设备识别与 Bootloader 解锁；内置命令行引擎调用官方 `platform-tools` 处理 4GB+ 大分区刷写、干跑预检（Pre-flight Report）、保留数据升级（Dirty Flash）、Magisk / KernelSU 引导镜像自动修补与多设备序列号隔离。
  * 强制执行“先通过第 5 步 ADB 验证目标序列号系统运行状态，才允许执行上锁”的防变砖门禁。

## 如何打包为独立 `PixelFlasher.exe`

### 方式一：本地一键打包（Windows）
1. 确保本机已安装 Python 3.8+（未安装可先运行 `install_python.bat`）。
2. 双击运行 **`build_exe.bat`**，脚本会自动创建隔离构建环境、安装 PyInstaller 并生成：
   * `dist\PixelFlasher.exe`（独立可执行程序，带自定义图标）
   * `dist\PixelFlasher.exe.sha256`（完整性校验清单）

### 方式二：GitHub Actions 云端自动构建
推送代码至 GitHub 后：
* 每次 `push` 自动执行 Python 与 JavaScript 语法检查；
* 推送版本标签（如 `git tag v4.1.0 && git push origin v4.1.0`）或在 Actions 页面手动触发工作流，云端会自动编译 `PixelFlasher.exe` 并附带 `SHA-256` 发布至 GitHub Release。

## 命令行参数说明

```text
PixelFlasher.exe                 启动本地服务并打开独立刷机台窗口
PixelFlasher.exe --no-browser    仅启动后台服务，不自动打开浏览器
PixelFlasher.exe --no-auto-exit  关闭页面后保持后台服务常驻
PixelFlasher.exe --update        交互式检查并更新本地镜像与 platform-tools
PixelFlasher.exe --update --auto 定时任务静默更新模式
PixelFlasher.exe --schedule      配置或删除 Windows 每周自动更新计划任务
PixelFlasher.exe --names         更新并打印 Pixel 机型代号字典
```
