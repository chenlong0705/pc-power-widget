# ⚡ 电脑能耗与温度实时监控桌面小组件 (PC Power & Thermal HUD)

一款基于 **PySide6 + Windows 原生 PDH (RAPL) + NVIDIA NVML + WDDM 通用显卡引擎 + psutil** 开发的轻量级毛玻璃桌面悬浮小组件。  
**无需管理员权限** · **无黑框子进程闪烁** · **极低资源占用 (< 0.3% CPU)** · **支持打包单文件跨电脑即装即用**。

---

## 🖼️ 界面预览

### 1. 完整能耗看板模式
![完整能耗看板模式](assets/preview_full.png)

### 2. 顶部迷你胶囊模式（双击空白处或点「迷你」一键折叠）
![迷你胶囊模式](assets/preview_mini.png)

---

## 📥 快速下载与安装（无需安装 Python，支持任意 64 位 Win10 / Win11 电脑）

前往 **[GitHub Releases 最新版本页面](https://github.com/chenlong0705/pc-power-widget/releases/latest)** 下载：

| 下载文件 | 说明 |
| :--- | :--- |
| **[PCPowerWidget_v1.0.0_Setup.exe](https://github.com/chenlong0705/pc-power-widget/releases/download/v1.0.0/PCPowerWidget_v1.0.0_Setup.exe)** | **推荐：图形化安装向导**（支持自定义路径、自动生成桌面/开始菜单图标、开机自启及 Windows 系统设置一键卸载） |
| **[PCPowerWidget_v1.0.0_Portable.exe](https://github.com/chenlong0705/pc-power-widget/releases/download/v1.0.0/PCPowerWidget_v1.0.0_Portable.exe)** | **免安装单文件绿色便携版**（单个 `.exe` 放 U 盘或发给其他电脑双击直接运行） |

> 📖 **给其他电脑安装的具体操作步骤与常见问题（如 Windows 首次运行安全提示处理）**，请查看仓库内的详细文档：👉 **[安装与下载说明.md](安装与下载说明.md)**

---

## ✨ 核心功能亮点

- **实时总能耗与累计电量统计**：实时计算 `CPU + GPU` 总功耗（W）、峰值功耗（W）、本次运行累计耗电量（Wh）、CPU/GPU 双色功耗占比条及 60 秒平滑动态波形曲线。
- **CPU 深度监测**：与任务管理器一致的利用率圆弧表、高精度实时温度（°C，三档色彩预警）、**封装功耗（Package W）**、**核心功耗（Core W）**、**实时有效睿频（GHz）**。
- **跨品牌 GPU 自适应监测**：
  - **NVIDIA 独显**：通过驱动原生 `nvml.dll` 直读核心负载、温度（°C）、显卡实时功耗（W）、核心频率（MHz）与显存进度条；
  - **AMD Radeon / Intel 核显或独显**：自动回退至 Windows WDDM 通用显卡性能计数器 + 注册表硬件识别（Intel 核显本自动关联 RAPL `PP1` 核显功耗）。
- **贴心桌面悬浮交互**：
  - 完整看板 / 迷你胶囊双形态无缝切换；
  - 边缘磁吸拖拽与位置自动记忆；
  - **鼠标穿透锁定**（游戏/全屏办公防误触，系统托盘右键随时解锁）；
  - 4 档背景毛玻璃透明度、3 档刷新率（0.5s / 1s / 2s）、一键开机自启。

---

## 🛠️ 从源码运行或自行打包（开发者）

```powershell
# 1. 安装依赖
pip install -r requirements.txt

# 2. 直接运行小组件
python widget.py

# 3. 重新打包生成独立 EXE 与 Setup 安装程序
.\build_exe.bat
```
