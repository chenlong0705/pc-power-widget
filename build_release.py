# -*- coding: utf-8 -*-
"""
一键打包发布脚本：编译独立单文件便携版 EXE 与图形化安装向导 Setup.exe
"""

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    os.chdir(ROOT)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--noconsole",
        "--name",
        "电脑能耗监控_便携版",
        "--icon",
        "app.ico",
        "--version-file",
        "version_info.txt",
        "--add-data",
        "app.ico;.",
        "--hidden-import",
        "installer",
    ]

    # 精确打包 Anaconda Python 标准扩展所需的 3 个微型底层 DLL，避免污染 Qt6 搜索路径
    conda_bin = r"D:\anaconda3\Library\bin"
    for dll_name in ("ffi.dll", "LIBBZ2.dll", "liblzma.dll"):
        dll_path = os.path.join(conda_bin, dll_name)
        if os.path.exists(dll_path):
            cmd.extend(["--add-binary", f"{dll_path};."])

    # 裁剪所有无需使用的庞大模块，减小体积并加快启动速度
    excluded = [
        "PySide6.QtNetwork",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtXml",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtSvg",
        "PySide6.QtSvgWidgets",
        "PySide6.QtDBus",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtPrintSupport",
        "PySide6.QtUiTools",
        "tkinter",
        "unittest",
        "ssl",
        "_ssl",
        "pydoc",
    ]
    for mod in excluded:
        cmd.extend(["--exclude-module", mod])

    cmd.append("widget.py")

    print("[1/2] Running PyInstaller...")
    res = subprocess.run(cmd)
    if res.returncode != 0:
        print("PyInstaller build failed!")
        return res.returncode

    portable_exe = os.path.join(ROOT, "dist", "电脑能耗监控_便携版.exe")
    setup_exe = os.path.join(ROOT, "dist", "电脑能耗监控_Setup_安装程序.exe")

    print("[2/2] Creating graphical Setup installer...")
    shutil.copy2(portable_exe, setup_exe)

    size_mb = os.path.getsize(portable_exe) / (1024 * 1024)
    print(f"Build complete! Size: {size_mb:.1f} MB")
    print(f"  Setup Installer : {setup_exe}")
    print(f"  Portable Single : {portable_exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
