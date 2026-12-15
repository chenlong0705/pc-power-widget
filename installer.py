# -*- coding: utf-8 -*-
"""
电脑能耗监控 v1.0.0 图形化安装与卸载向导模块
- 当可执行文件名包含 Setup / 安装，或带 --setup 参数时启动图形化安装向导；
- 当带 --uninstall 参数时启动图形化卸载流程（集成至 Windows「设置 -> 应用 -> 已安装的应用」）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import winreg

from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


APP_ID = "PCPowerWidget"
APP_DISPLAY_NAME = "电脑能耗监控"
APP_VERSION = "1.0.0"
APP_PUBLISHER = "PC Power HUD"
INSTALLED_EXE_NAME = "PCPowerWidget.exe"

RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL_REG_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}"


def get_bundled_path(filename: str) -> str:
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, filename)


def default_install_dir() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app_data, "Programs", APP_ID)


def stop_other_instances() -> None:
    my_pid = os.getpid()
    for proc_name in (INSTALLED_EXE_NAME, "电脑能耗监控_便携版.exe"):
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", proc_name, "/FI", f"PID ne {my_pid}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass


def create_shortcut(lnk_path: str, target_path: str, work_dir: str, icon_path: str, desc: str, args: str = "") -> None:
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    arg_stmt = f"$lnk.Arguments = '{args}'; " if args else ""
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$lnk = $ws.CreateShortcut('{lnk_path}'); "
        f"$lnk.TargetPath = '{target_path}'; "
        f"{arg_stmt}"
        f"$lnk.WorkingDirectory = '{work_dir}'; "
        f"$lnk.IconLocation = '{icon_path},0'; "
        f"$lnk.Description = '{desc}'; "
        "$lnk.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def desktop_shortcut_path() -> str:
    desk = os.path.join(os.path.expanduser("~"), "Desktop")
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as k:
            val, _ = winreg.QueryValueEx(k, "Desktop")
            expanded = os.path.expandvars(str(val))
            if os.path.isdir(expanded):
                desk = expanded
    except OSError:
        pass
    return os.path.join(desk, f"{APP_DISPLAY_NAME}.lnk")


def start_menu_dir() -> str:
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", APP_DISPLAY_NAME)


def register_uninstaller(install_dir: str, main_exe: str, size_kb: int) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_DISPLAY_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, APP_PUBLISHER)
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, f"{main_exe},0")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{main_exe}" --uninstall')
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, max(1024, size_kb))
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def set_autostart(enable: bool, main_exe: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, f'"{main_exe}"')
            else:
                try:
                    winreg.DeleteValue(key, APP_ID)
                except OSError:
                    pass
    except OSError:
        pass


class InstallerWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_DISPLAY_NAME} v{APP_VERSION} 安装向导")
        self.setFixedSize(490, 380)
        ico = get_bundled_path("app.ico")
        if os.path.exists(ico):
            self.setWindowIcon(QIcon(ico))

        self.setStyleSheet(
            """
            QWidget {
                background-color: #0F172A;
                color: #F1F5F9;
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
            }
            QFrame#Card {
                background-color: #1E293B;
                border: 1px solid #334155;
                border-radius: 12px;
            }
            QLineEdit {
                background-color: #0F172A;
                border: 1px solid #334155;
                border-radius: 7px;
                padding: 6px 10px;
                color: #E2E8F0;
                font-size: 12px;
            }
            QCheckBox {
                background-color: transparent;
                font-size: 12px;
                color: #CBD5E1;
                spacing: 8px;
            }
            QPushButton#BrowseBtn {
                background-color: #334155;
                border: none;
                border-radius: 7px;
                padding: 6px 14px;
                color: #F1F5F9;
                font-weight: 600;
            }
            QPushButton#BrowseBtn:hover {
                background-color: #475569;
            }
            QPushButton#InstallBtn {
                background-color: #0284C7;
                border: none;
                border-radius: 9px;
                padding: 10px 28px;
                color: #FFFFFF;
                font-size: 14px;
                font-weight: 700;
            }
            QPushButton#InstallBtn:hover {
                background-color: #0EA5E9;
            }
            QPushButton#InstallBtn:disabled {
                background-color: #334155;
                color: #94A3B8;
            }
            QProgressBar {
                background-color: #1E293B;
                border: 1px solid #334155;
                border-radius: 6px;
                height: 10px;
                text-align: center;
            }
            QProgressBar::chunk {
                background-color: #38BDF8;
                border-radius: 5px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 20)
        root.setSpacing(13)

        title = QLabel(f"⚡ {APP_DISPLAY_NAME} v{APP_VERSION} 安装向导")
        title.setStyleSheet("font-size: 19px; font-weight: 800; color: #38BDF8;")
        root.addWidget(title)

        sub = QLabel(
            "实时显示 CPU / GPU 功耗、温度、频率、显存与累计电量的桌面悬浮组件。\n"
            "已内置完整运行环境，可在任意 64 位 Windows 10 / 11 电脑上直接安装运行。"
        )
        sub.setStyleSheet("font-size: 12px; color: #94A3B8;")
        sub.setWordWrap(True)
        root.addWidget(sub)

        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        dir_lbl = QLabel("目标安装文件夹：")
        dir_lbl.setStyleSheet("background: transparent; font-size: 12px; font-weight: 600; color: #E2E8F0;")
        cl.addWidget(dir_lbl)

        dir_row = QHBoxLayout()
        self._dir_edit = QLineEdit(default_install_dir())
        dir_row.addWidget(self._dir_edit, stretch=1)

        browse_btn = QPushButton("浏览...")
        browse_btn.setObjectName("BrowseBtn")
        browse_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        browse_btn.clicked.connect(self._choose_dir)
        dir_row.addWidget(browse_btn)
        cl.addLayout(dir_row)

        self._chk_desktop = QCheckBox("创建桌面快捷方式")
        self._chk_desktop.setChecked(True)
        cl.addWidget(self._chk_desktop)

        self._chk_startmenu = QCheckBox("添加到「开始」菜单（含卸载快捷方式）")
        self._chk_startmenu.setChecked(True)
        cl.addWidget(self._chk_startmenu)

        self._chk_autostart = QCheckBox("开机自动启动小组件")
        self._chk_autostart.setChecked(False)
        cl.addWidget(self._chk_autostart)

        self._chk_launch = QCheckBox("安装完成后立即启动")
        self._chk_launch.setChecked(True)
        cl.addWidget(self._chk_launch)

        root.addWidget(card)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        root.addWidget(self._progress)

        btn_row = QHBoxLayout()
        self._status_lbl = QLabel("准备就绪")
        self._status_lbl.setStyleSheet("font-size: 12px; color: #94A3B8;")
        btn_row.addWidget(self._status_lbl)
        btn_row.addStretch(1)

        self._install_btn = QPushButton("立即安装")
        self._install_btn.setObjectName("InstallBtn")
        self._install_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._install_btn.clicked.connect(self._do_install)
        btn_row.addWidget(self._install_btn)

        root.addLayout(btn_row)

    def _choose_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择安装目录", self._dir_edit.text())
        if chosen:
            if not chosen.lower().endswith(APP_ID.lower()):
                chosen = os.path.join(chosen, APP_ID)
            self._dir_edit.setText(os.path.normpath(chosen))

    def _do_install(self) -> None:
        install_dir = os.path.normpath(self._dir_edit.text().strip())
        if not install_dir:
            QMessageBox.warning(self, "提示", "请选择有效的安装目录。")
            return

        if not getattr(sys, "frozen", False):
            QMessageBox.warning(self, "源码模式", "请使用打包后的 Setup.exe 运行安装流程。")
            return

        src_exe = os.path.abspath(sys.executable)
        dst_exe = os.path.join(install_dir, INSTALLED_EXE_NAME)

        self._install_btn.setEnabled(False)
        try:
            self._status_lbl.setText("正在停止运行中的旧实例...")
            self._progress.setValue(15)
            QApplication.processEvents()
            stop_other_instances()

            self._status_lbl.setText("正在部署程序文件...")
            self._progress.setValue(45)
            QApplication.processEvents()
            os.makedirs(install_dir, exist_ok=True)

            if os.path.normcase(src_exe) != os.path.normcase(dst_exe):
                shutil.copy2(src_exe, dst_exe)

            ico_src = get_bundled_path("app.ico")
            if os.path.exists(ico_src):
                shutil.copy2(ico_src, os.path.join(install_dir, "app.ico"))

            self._status_lbl.setText("正在配置快捷方式与系统应用信息...")
            self._progress.setValue(80)
            QApplication.processEvents()

            desc = "桌面实时 CPU/GPU 能耗与温度监控小组件"
            if self._chk_desktop.isChecked():
                create_shortcut(desktop_shortcut_path(), dst_exe, install_dir, dst_exe, desc)

            if self._chk_startmenu.isChecked():
                sm_dir = start_menu_dir()
                create_shortcut(
                    os.path.join(sm_dir, f"{APP_DISPLAY_NAME}.lnk"),
                    dst_exe,
                    install_dir,
                    dst_exe,
                    desc,
                )
                create_shortcut(
                    os.path.join(sm_dir, f"卸载 {APP_DISPLAY_NAME}.lnk"),
                    dst_exe,
                    install_dir,
                    dst_exe,
                    f"卸载 {APP_DISPLAY_NAME}",
                    args="--uninstall",
                )

            set_autostart(self._chk_autostart.isChecked(), dst_exe)
            size_kb = int(os.path.getsize(dst_exe) / 1024)
            register_uninstaller(install_dir, dst_exe, size_kb)

            self._progress.setValue(100)
            self._status_lbl.setText("安装完成！")
            QApplication.processEvents()

            if self._chk_launch.isChecked():
                subprocess.Popen([dst_exe], cwd=install_dir, close_fds=True)
            else:
                QMessageBox.information(
                    self,
                    "安装完成",
                    f"「{APP_DISPLAY_NAME}」已成功安装至：\n{install_dir}",
                )

            self.close()
        except Exception as e:
            self._install_btn.setEnabled(True)
            self._status_lbl.setText("安装失败")
            QMessageBox.critical(
                self,
                "安装出错",
                f"安装过程中遇到权限或写入错误：\n{e}\n\n建议使用默认的当前用户目录安装，或右键「以管理员身份运行」。",
            )


def run_setup_wizard() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    win = InstallerWindow()
    win.show()
    return app.exec()


def run_uninstall_wizard() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    ico = get_bundled_path("app.ico")
    if os.path.exists(ico):
        app.setWindowIcon(QIcon(ico))

    install_dir = os.path.dirname(os.path.abspath(sys.executable))
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as k:
            loc, _ = winreg.QueryValueEx(k, "InstallLocation")
            if loc and os.path.isdir(str(loc)):
                install_dir = str(loc)
    except OSError:
        pass

    ans = QMessageBox.question(
        None,
        f"卸载 {APP_DISPLAY_NAME}",
        f"确定要从电脑上卸载「{APP_DISPLAY_NAME}」吗？",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
    )
    if ans != QMessageBox.StandardButton.Yes:
        return 0

    stop_other_instances()

    # 清理桌面与开始菜单快捷方式
    desk_lnk = desktop_shortcut_path()
    if os.path.exists(desk_lnk):
        try:
            os.remove(desk_lnk)
        except OSError:
            pass

    sm_dir = start_menu_dir()
    if os.path.isdir(sm_dir):
        shutil.rmtree(sm_dir, ignore_errors=True)

    # 清理开机自启与卸载注册表项
    set_autostart(False, "")
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY)
    except OSError:
        pass

    QMessageBox.information(None, "卸载完成", f"「{APP_DISPLAY_NAME}」已从你的电脑卸载完毕。")

    # 退出后自动清理安装目录
    if os.path.isdir(install_dir) and APP_ID.lower() in install_dir.lower():
        cmd = f'ping 127.0.0.1 -n 3 >nul & rmdir /s /q "{install_dir}"'
        subprocess.Popen(
            ["cmd.exe", "/c", cmd],
            creationflags=subprocess.CREATE_NO_WINDOW,
            close_fds=True,
        )
    return 0
