# -*- coding: utf-8 -*-
"""
桌面实时能耗与硬件温度悬浮小组件 (PySide6 独立发行版)
支持：
- 跨电脑通用运行 (Intel/AMD CPU + NVIDIA 独显 / AMD Radeon / Intel 核显自适应)
- 完整看板模式 / 顶部迷你胶囊模式 一键切换 (或双击空白处)
- 实时总功耗 (W)、峰值功耗、累计电量 (Wh) 与 60 秒动态波形图
- CPU / GPU 占用率圆弧仪表、温度颜色预警、实时功耗、频率与显存条
- 置顶开关、透明度调节、刷新率切换、鼠标穿透锁定、开机自启、单实例防重开
"""

from __future__ import annotations

from collections import deque
import ctypes
import json
import os
import subprocess
import sys
from typing import Deque, List, Optional
import winreg

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from monitor import HardwareSnapshot, SystemTelemetryMonitor


APP_NAME = "PCPowerWidget"
APP_DISPLAY_NAME = "电脑能耗监控"
RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
HISTORY_LEN = 60


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_resource_path(rel_path: str) -> str:
    if is_frozen_exe():
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, rel_path)


def get_user_data_dir() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(local_app_data, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


SETTINGS_PATH = os.path.join(get_user_data_dir(), "settings.json")


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart_enabled(enable: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                if is_frozen_exe():
                    cmd = f'"{sys.executable}"'
                else:
                    script = os.path.abspath(__file__)
                    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                    exe = pyw if os.path.exists(pyw) else sys.executable
                    cmd = f'"{exe}" "{script}"'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except OSError:
                    pass
        return True
    except OSError:
        return False


def temp_color(temp_c: Optional[float]) -> QColor:
    if temp_c is None:
        return QColor("#94A3B8")
    if temp_c < 65.0:
        return QColor("#34D399")
    if temp_c < 82.0:
        return QColor("#FBBF24")
    return QColor("#FB7185")


def load_color(pct: float) -> QColor:
    if pct < 50.0:
        return QColor("#38BDF8")
    if pct < 80.0:
        return QColor("#FBBF24")
    return QColor("#FB7185")


def power_color(watts: float) -> QColor:
    if watts < 35.0:
        return QColor("#34D399")
    if watts < 75.0:
        return QColor("#38BDF8")
    if watts < 120.0:
        return QColor("#FBBF24")
    return QColor("#FB7185")


def format_net_speed(kbps: float) -> str:
    if kbps >= 1024.0:
        return f"{kbps / 1024.0:.1f} MB/s"
    if kbps >= 10.0:
        return f"{kbps:.0f} KB/s"
    return f"{kbps:.1f} KB/s"


def format_duration(seconds: float) -> str:
    sec = int(max(0, seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h{m:02d}m"
    return f"{m:02d}:{s:02d}"


def build_app_icon(accent: QColor = QColor("#38BDF8")) -> QIcon:
    ico_file = get_resource_path("app.ico")
    if os.path.exists(ico_file):
        return QIcon(ico_file)

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    p.setBrush(QColor(15, 23, 42, 240))
    p.setPen(QPen(accent, 3))
    p.drawRoundedRect(QRectF(4, 4, 56, 56), 14, 14)

    bolt = QPainterPath()
    bolt.moveTo(36, 12)
    bolt.lineTo(20, 35)
    bolt.lineTo(31, 35)
    bolt.lineTo(27, 52)
    bolt.lineTo(44, 29)
    bolt.lineTo(33, 29)
    bolt.closeSubpath()

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(accent)
    p.drawPath(bolt)
    p.end()
    return QIcon(pix)


class SparklineWidget(QWidget):
    """平滑抗锯齿实时波形曲线组件"""

    def __init__(
        self,
        color: QColor = QColor("#38BDF8"),
        fixed_max: Optional[float] = None,
        min_ceil: float = 30.0,
        height: int = 34,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._values: Deque[float] = deque([0.0] * HISTORY_LEN, maxlen=HISTORY_LEN)
        self._color = color
        self._fixed_max = fixed_max
        self._min_ceil = min_ceil
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_color(self, color: QColor) -> None:
        self._color = color
        self.update()

    def push_value(self, val: float) -> None:
        self._values.append(max(0.0, float(val)))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        if w <= 4 or h <= 4 or len(self._values) < 2:
            return

        p.setPen(QPen(QColor(255, 255, 255, 16), 1, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(0, h * 0.5), QPointF(w, h * 0.5))

        vals: List[float] = list(self._values)
        max_v = self._fixed_max if self._fixed_max is not None else max(max(vals) * 1.15, self._min_ceil)
        max_v = max(max_v, 1.0)

        pad_top = 3.0
        pad_bot = 2.0
        usable_h = h - pad_top - pad_bot
        step_x = w / (len(vals) - 1)

        pts = [
            QPointF(i * step_x, pad_top + usable_h * (1.0 - min(1.0, v / max_v)))
            for i, v in enumerate(vals)
        ]

        line_path = QPainterPath()
        line_path.moveTo(pts[0])
        for i in range(1, len(pts)):
            prev = pts[i - 1]
            curr = pts[i]
            mid_x = (prev.x() + curr.x()) * 0.5
            line_path.cubicTo(QPointF(mid_x, prev.y()), QPointF(mid_x, curr.y()), curr)

        fill_path = QPainterPath(line_path)
        fill_path.lineTo(QPointF(w, h))
        fill_path.lineTo(QPointF(0, h))
        fill_path.closeSubpath()

        grad = QLinearGradient(0, 0, 0, h)
        c_top = QColor(self._color)
        c_top.setAlpha(88)
        c_bot = QColor(self._color)
        c_bot.setAlpha(4)
        grad.setColorAt(0.0, c_top)
        grad.setColorAt(1.0, c_bot)

        p.fillPath(fill_path, grad)
        p.setPen(QPen(self._color, 1.7))
        p.drawPath(line_path)


class ArcGaugeWidget(QWidget):
    """圆弧百分比仪表盘"""

    def __init__(self, size: int = 54, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._percent = 0.0
        self._color = QColor("#38BDF8")
        self.setFixedSize(size, size)

    def set_value(self, pct: float, color: Optional[QColor] = None) -> None:
        self._percent = max(0.0, min(100.0, float(pct)))
        self._color = color if color is not None else load_color(self._percent)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        s = float(min(self.width(), self.height()))
        margin = 5.0
        rect = QRectF(margin, margin, s - margin * 2, s - margin * 2)

        start_angle = 225 * 16
        total_span = -270 * 16

        bg_pen = QPen(QColor(255, 255, 255, 28), 4.8)
        bg_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(bg_pen)
        p.drawArc(rect, start_angle, total_span)

        val_span = int(total_span * (self._percent / 100.0))
        if abs(val_span) > 0:
            fg_pen = QPen(self._color, 4.8)
            fg_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(fg_pen)
            p.drawArc(rect, start_angle, val_span)

        p.setPen(QColor("#F8FAFC"))
        font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        p.setFont(font)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{self._percent:.0f}%")


class ThinProgressBar(QWidget):
    """极简圆角进度条"""

    def __init__(self, height: int = 5, color: QColor = QColor("#38BDF8"), parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._pct = 0.0
        self._color = color
        self.setFixedHeight(height)

    def set_value(self, pct: float, color: Optional[QColor] = None) -> None:
        self._pct = max(0.0, min(100.0, float(pct)))
        if color is not None:
            self._color = color
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        r = h * 0.5

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 28))
        p.drawRoundedRect(QRectF(0, 0, w, h), r, r)

        fill_w = w * (self._pct / 100.0)
        if fill_w > 1.5:
            p.setBrush(self._color)
            p.drawRoundedRect(QRectF(0, 0, max(h, fill_w), h), r, r)


class PowerSplitBar(QWidget):
    """CPU / GPU 功耗占比双色分界条"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cpu_ratio = 0.5
        self.setFixedHeight(5)

    def set_split(self, cpu_w: float, gpu_w: float) -> None:
        tot = max(0.01, cpu_w + gpu_w)
        self._cpu_ratio = max(0.0, min(1.0, cpu_w / tot))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        r = h * 0.5

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#A78BFA"))
        p.drawRoundedRect(QRectF(0, 0, w, h), r, r)

        cw = w * self._cpu_ratio
        if cw > 2.0:
            p.setBrush(QColor("#38BDF8"))
            p.drawRoundedRect(QRectF(0, 0, max(h, cw), h), r, r)


class GlassCard(QFrame):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("GlassCard")


class DesktopPowerWidget(QWidget):
    """桌面能耗与温度实时监控主窗口"""

    def __init__(self) -> None:
        super().__init__()
        self._monitor = SystemTelemetryMonitor()
        self._drag_offset: Optional[QPoint] = None
        self._settings = self._load_settings()

        self._mini_mode: bool = bool(self._settings.get("mini_mode", False))
        self._always_on_top: bool = bool(self._settings.get("always_on_top", True))
        self._click_through: bool = False
        self._bg_opacity: float = float(self._settings.get("opacity", 0.92))
        self._interval_ms: int = int(self._settings.get("interval_ms", 1000))

        self.setWindowIcon(build_app_icon())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._apply_window_flags(show_after=False)
        self.setWindowTitle(APP_DISPLAY_NAME)

        self._setup_styles()
        self._build_ui()
        self._setup_tray()
        self._restore_position()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_metrics)
        self._timer.start(self._interval_ms)

        QTimer.singleShot(120, self._refresh_metrics)

    def _load_settings(self) -> dict:
        if os.path.exists(SETTINGS_PATH):
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        return {}

    def _save_settings(self) -> None:
        data = {
            "x": self.x(),
            "y": self.y(),
            "mini_mode": self._mini_mode,
            "always_on_top": self._always_on_top,
            "opacity": round(self._bg_opacity, 2),
            "interval_ms": self._interval_ms,
        }
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _apply_window_flags(self, show_after: bool = True) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setWindowFlags(flags)
        if show_after:
            self.show()

    def _setup_styles(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
                color: #F1F5F9;
            }
            QFrame#GlassCard {
                background-color: rgba(255, 255, 255, 12);
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: 12px;
            }
            QLabel#TitleLabel {
                font-size: 12px;
                font-weight: 700;
                color: #E2E8F0;
            }
            QLabel#BadgeLabel {
                font-size: 11px;
                font-weight: 600;
                padding: 2px 7px;
                border-radius: 8px;
                background-color: rgba(56, 189, 248, 28);
                color: #7DD3FC;
            }
            QLabel#TempBadge {
                font-size: 12px;
                font-weight: 700;
                padding: 2px 8px;
                border-radius: 8px;
                background-color: rgba(255, 255, 255, 16);
            }
            QLabel#SectionTitle {
                font-size: 12px;
                font-weight: 700;
                color: #F8FAFC;
            }
            QLabel#SubMetric {
                font-size: 11px;
                color: #94A3B8;
            }
            QLabel#MetricValue {
                font-size: 11px;
                font-weight: 600;
                color: #E2E8F0;
            }
            QPushButton#TopBtn {
                background-color: rgba(255, 255, 255, 14);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 7px;
                color: #CBD5E1;
                font-size: 11px;
                font-weight: 600;
                padding: 2px 7px;
            }
            QPushButton#TopBtn:hover {
                background-color: rgba(56, 189, 248, 45);
                color: #FFFFFF;
            }
            QPushButton#TopBtnActive {
                background-color: rgba(56, 189, 248, 55);
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: 7px;
                color: #7DD3FC;
                font-size: 11px;
                font-weight: 700;
                padding: 2px 7px;
            }
            QPushButton#CloseBtn {
                background-color: rgba(255, 255, 255, 12);
                border: none;
                border-radius: 7px;
                color: #94A3B8;
                font-size: 13px;
                font-weight: 700;
                padding: 1px 7px;
            }
            QPushButton#CloseBtn:hover {
                background-color: rgba(244, 63, 94, 180);
                color: #FFFFFF;
            }
            QMenu {
                background-color: #0F172A;
                border: 1px solid #334155;
                border-radius: 8px;
                padding: 5px;
                color: #E2E8F0;
                font-size: 12px;
            }
            QMenu::item {
                padding: 6px 22px 6px 12px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: #1E293B;
                color: #38BDF8;
            }
            QMenu::separator {
                height: 1px;
                background: #1E293B;
                margin: 4px 6px;
            }
            """
        )

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(12, 10, 12, 12)
        self._root_layout.setSpacing(8)

        # ================= 1. 完整看板容器 =================
        self._full_container = QWidget(self)
        full_layout = QVBoxLayout(self._full_container)
        full_layout.setContentsMargins(0, 0, 0, 0)
        full_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)

        self._title_lbl = QLabel("⚡ 能耗与温度")
        self._title_lbl.setObjectName("TitleLabel")
        header.addWidget(self._title_lbl)

        self._power_src_badge = QLabel("AC 电源")
        self._power_src_badge.setObjectName("BadgeLabel")
        header.addWidget(self._power_src_badge)

        header.addStretch(1)

        self._mini_btn = QPushButton("迷你")
        self._mini_btn.setObjectName("TopBtn")
        self._mini_btn.setToolTip("切换到顶部紧凑胶囊条 (也可双击空白处)")
        self._mini_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._mini_btn.clicked.connect(self.toggle_mini_mode)
        header.addWidget(self._mini_btn)

        self._pin_btn = QPushButton("置顶")
        self._pin_btn.setToolTip("切换窗口始终置顶")
        self._pin_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._pin_btn.clicked.connect(self.toggle_always_on_top)
        header.addWidget(self._pin_btn)
        self._refresh_pin_btn_style()

        self._hide_btn = QPushButton("−")
        self._hide_btn.setObjectName("TopBtn")
        self._hide_btn.setToolTip("最小化到系统托盘")
        self._hide_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._hide_btn.clicked.connect(self.hide_to_tray)
        header.addWidget(self._hide_btn)

        self._close_btn = QPushButton("×")
        self._close_btn.setObjectName("CloseBtn")
        self._close_btn.setToolTip("退出小组件")
        self._close_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._close_btn.clicked.connect(self.quit_app)
        header.addWidget(self._close_btn)

        full_layout.addLayout(header)

        # --- 核心总能耗卡片 ---
        power_card = GlassCard()
        pc_layout = QVBoxLayout(power_card)
        pc_layout.setContentsMargins(12, 10, 12, 10)
        pc_layout.setSpacing(6)

        pc_top = QHBoxLayout()
        pc_left = QVBoxLayout()
        pc_left.setSpacing(1)
        lbl_tot_caption = QLabel("实时计算总功耗 (CPU + GPU)")
        lbl_tot_caption.setObjectName("SubMetric")
        pc_left.addWidget(lbl_tot_caption)

        self._total_power_lbl = QLabel("--.- W")
        self._total_power_lbl.setStyleSheet("font-size: 24px; font-weight: 800; color: #34D399;")
        pc_left.addWidget(self._total_power_lbl)
        pc_top.addLayout(pc_left)

        pc_top.addStretch(1)

        pc_right = QVBoxLayout()
        pc_right.setSpacing(3)
        pc_right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._peak_power_lbl = QLabel("峰值: --.- W")
        self._peak_power_lbl.setObjectName("MetricValue")
        self._peak_power_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        pc_right.addWidget(self._peak_power_lbl)

        self._energy_wh_lbl = QLabel("累计: 0.000 Wh (00:00)")
        self._energy_wh_lbl.setObjectName("SubMetric")
        self._energy_wh_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        pc_right.addWidget(self._energy_wh_lbl)
        pc_top.addLayout(pc_right)

        pc_layout.addLayout(pc_top)

        self._split_bar = PowerSplitBar()
        pc_layout.addWidget(self._split_bar)

        self._split_caption = QLabel("CPU -- W · GPU -- W")
        self._split_caption.setObjectName("SubMetric")
        pc_layout.addWidget(self._split_caption)

        self._power_spark = SparklineWidget(color=QColor("#34D399"), fixed_max=None, min_ceil=35.0, height=34)
        pc_layout.addWidget(self._power_spark)

        full_layout.addWidget(power_card)

        # --- CPU 详情卡片 ---
        cpu_card = GlassCard()
        cpu_layout = QVBoxLayout(cpu_card)
        cpu_layout.setContentsMargins(12, 10, 12, 9)
        cpu_layout.setSpacing(6)

        cpu_head = QHBoxLayout()
        self._cpu_title_lbl = QLabel(f"CPU · {self._monitor.cpu_short_name}")
        self._cpu_title_lbl.setObjectName("SectionTitle")
        self._cpu_title_lbl.setToolTip(self._monitor.cpu_full_name)
        cpu_head.addWidget(self._cpu_title_lbl)
        cpu_head.addStretch(1)

        self._cpu_temp_badge = QLabel("--.- °C")
        self._cpu_temp_badge.setObjectName("TempBadge")
        cpu_head.addWidget(self._cpu_temp_badge)
        cpu_layout.addLayout(cpu_head)

        cpu_body = QHBoxLayout()
        cpu_body.setSpacing(10)
        self._cpu_gauge = ArcGaugeWidget(size=52)
        cpu_body.addWidget(self._cpu_gauge)

        cpu_info = QVBoxLayout()
        cpu_info.setSpacing(4)
        self._cpu_power_lbl = QLabel("封装: --.- W   核心: --.- W")
        self._cpu_power_lbl.setObjectName("MetricValue")
        cpu_info.addWidget(self._cpu_power_lbl)

        self._cpu_freq_lbl = QLabel("实时睿频: -.-- GHz")
        self._cpu_freq_lbl.setObjectName("SubMetric")
        cpu_info.addWidget(self._cpu_freq_lbl)

        self._cpu_spark = SparklineWidget(color=QColor("#38BDF8"), fixed_max=100.0, height=24)
        cpu_info.addWidget(self._cpu_spark)

        cpu_body.addLayout(cpu_info, stretch=1)
        cpu_layout.addLayout(cpu_body)
        full_layout.addWidget(cpu_card)

        # --- GPU 详情卡片 ---
        gpu_card = GlassCard()
        gpu_layout = QVBoxLayout(gpu_card)
        gpu_layout.setContentsMargins(12, 10, 12, 9)
        gpu_layout.setSpacing(6)

        gpu_head = QHBoxLayout()
        self._gpu_title_lbl = QLabel("GPU · 检测中...")
        self._gpu_title_lbl.setObjectName("SectionTitle")
        gpu_head.addWidget(self._gpu_title_lbl)
        gpu_head.addStretch(1)

        self._gpu_temp_badge = QLabel("-- °C")
        self._gpu_temp_badge.setObjectName("TempBadge")
        gpu_head.addWidget(self._gpu_temp_badge)
        gpu_layout.addLayout(gpu_head)

        gpu_body = QHBoxLayout()
        gpu_body.setSpacing(10)
        self._gpu_gauge = ArcGaugeWidget(size=52)
        gpu_body.addWidget(self._gpu_gauge)

        gpu_info = QVBoxLayout()
        gpu_info.setSpacing(4)
        self._gpu_power_lbl = QLabel("功耗: --.- W   核心频率: --- MHz")
        self._gpu_power_lbl.setObjectName("MetricValue")
        gpu_info.addWidget(self._gpu_power_lbl)

        self._gpu_vram_lbl = QLabel("显存: -.- / -.- GB (--%)")
        self._gpu_vram_lbl.setObjectName("SubMetric")
        gpu_info.addWidget(self._gpu_vram_lbl)

        self._gpu_vram_bar = ThinProgressBar(height=4, color=QColor("#A78BFA"))
        gpu_info.addWidget(self._gpu_vram_bar)

        self._gpu_spark = SparklineWidget(color=QColor("#A78BFA"), fixed_max=100.0, height=22)
        gpu_info.addWidget(self._gpu_spark)

        gpu_body.addLayout(gpu_info, stretch=1)
        gpu_layout.addLayout(gpu_body)
        full_layout.addWidget(gpu_card)

        # --- 底部系统内存与网络状态栏 ---
        sys_card = GlassCard()
        sys_layout = QVBoxLayout(sys_card)
        sys_layout.setContentsMargins(12, 8, 12, 8)
        sys_layout.setSpacing(5)

        sys_row = QHBoxLayout()
        self._ram_lbl = QLabel("内存 --.- / --.- GB (--%)")
        self._ram_lbl.setObjectName("MetricValue")
        sys_row.addWidget(self._ram_lbl)
        sys_row.addStretch(1)

        self._net_lbl = QLabel("↓ 0 KB/s  ↑ 0 KB/s")
        self._net_lbl.setObjectName("SubMetric")
        sys_row.addWidget(self._net_lbl)
        sys_layout.addLayout(sys_row)

        self._ram_bar = ThinProgressBar(height=4, color=QColor("#38BDF8"))
        sys_layout.addWidget(self._ram_bar)

        full_layout.addWidget(sys_card)
        self._root_layout.addWidget(self._full_container)

        # ================= 2. 迷你胶囊栏容器 =================
        self._mini_container = QWidget(self)
        mini_layout = QHBoxLayout(self._mini_container)
        mini_layout.setContentsMargins(4, 0, 2, 0)
        mini_layout.setSpacing(8)

        self._mini_power_lbl = QLabel("⚡ --.-W")
        self._mini_power_lbl.setStyleSheet("font-size: 12px; font-weight: 800; color: #34D399;")
        mini_layout.addWidget(self._mini_power_lbl)

        sep1 = QLabel("|")
        sep1.setStyleSheet("color: rgba(255,255,255,40);")
        mini_layout.addWidget(sep1)

        self._mini_cpu_lbl = QLabel("CPU --% · --°C")
        self._mini_cpu_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #E2E8F0;")
        mini_layout.addWidget(self._mini_cpu_lbl)

        sep2 = QLabel("|")
        sep2.setStyleSheet("color: rgba(255,255,255,40);")
        mini_layout.addWidget(sep2)

        self._mini_gpu_lbl = QLabel("GPU --% · --°C")
        self._mini_gpu_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #E2E8F0;")
        mini_layout.addWidget(self._mini_gpu_lbl)

        sep3 = QLabel("|")
        sep3.setStyleSheet("color: rgba(255,255,255,40);")
        mini_layout.addWidget(sep3)

        self._mini_ram_lbl = QLabel("RAM --%")
        self._mini_ram_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        mini_layout.addWidget(self._mini_ram_lbl)

        expand_btn = QPushButton("展开")
        expand_btn.setObjectName("TopBtn")
        expand_btn.setToolTip("展开完整能耗看板")
        expand_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        expand_btn.clicked.connect(self.toggle_mini_mode)
        mini_layout.addWidget(expand_btn)

        self._root_layout.addWidget(self._mini_container)
        self._apply_mode_geometry()

    def _apply_mode_geometry(self) -> None:
        if self._mini_mode:
            self._full_container.hide()
            self._mini_container.show()
            self._root_layout.setContentsMargins(12, 7, 10, 7)
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setFixedWidth(456)
            self.adjustSize()
            self.setFixedHeight(self.sizeHint().height())
        else:
            self._mini_container.hide()
            self._full_container.show()
            self._root_layout.setContentsMargins(12, 10, 12, 12)
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setFixedWidth(368)
            self.adjustSize()
            self.setFixedHeight(self.sizeHint().height())

    def _refresh_pin_btn_style(self) -> None:
        self._pin_btn.setObjectName("TopBtnActive" if self._always_on_top else "TopBtn")
        self._pin_btn.style().unpolish(self._pin_btn)
        self._pin_btn.style().polish(self._pin_btn)

    def _restore_position(self) -> None:
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
        saved_x = self._settings.get("x")
        saved_y = self._settings.get("y")
        if isinstance(saved_x, int) and isinstance(saved_y, int):
            x = max(avail.left(), min(saved_x, avail.right() - self.width()))
            y = max(avail.top(), min(saved_y, avail.bottom() - self.height()))
            self.move(x, y)
        else:
            self.move(avail.right() - self.width() - 24, avail.top() + 24)

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(build_app_icon(), self)
        self._tray.setToolTip(APP_DISPLAY_NAME)
        self._tray.setContextMenu(self._build_context_menu())
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _build_context_menu(self) -> QMenu:
        menu = QMenu(self)

        act_show = QAction("显示 / 隐藏主窗口", self)
        act_show.triggered.connect(self._toggle_visibility)
        menu.addAction(act_show)

        act_mini = QAction("迷你胶囊模式", self, checkable=True)
        act_mini.setChecked(self._mini_mode)
        act_mini.triggered.connect(self.toggle_mini_mode)
        menu.addAction(act_mini)

        act_top = QAction("始终置顶", self, checkable=True)
        act_top.setChecked(self._always_on_top)
        act_top.triggered.connect(self.toggle_always_on_top)
        menu.addAction(act_top)

        act_lock = QAction("鼠标穿透锁定 (防误触，托盘右键可解锁)", self, checkable=True)
        act_lock.setChecked(self._click_through)
        act_lock.triggered.connect(self.toggle_click_through)
        menu.addAction(act_lock)

        menu.addSeparator()

        opacity_menu = menu.addMenu("背景透明度")
        op_group = QActionGroup(opacity_menu)
        for label, val in [("不透明 (98%)", 0.98), ("标准毛玻璃 (92%)", 0.92), ("通透 (82%)", 0.82), ("极简半透 (70%)", 0.70)]:
            act = QAction(label, opacity_menu, checkable=True)
            act.setChecked(abs(self._bg_opacity - val) < 0.03)
            act.triggered.connect(lambda _checked=False, v=val: self.set_bg_opacity(v))
            op_group.addAction(act)
            opacity_menu.addAction(act)

        rate_menu = menu.addMenu("采样刷新间隔")
        rate_group = QActionGroup(rate_menu)
        for label, ms in [("极速 (0.5 秒)", 500), ("标准 (1.0 秒)", 1000), ("节能 (2.0 秒)", 2000)]:
            act = QAction(label, rate_menu, checkable=True)
            act.setChecked(self._interval_ms == ms)
            act.triggered.connect(lambda _checked=False, m=ms: self.set_refresh_interval(m))
            rate_group.addAction(act)
            rate_menu.addAction(act)

        menu.addSeparator()

        act_autostart = QAction("开机自动启动", self, checkable=True)
        act_autostart.setChecked(is_autostart_enabled())
        act_autostart.triggered.connect(self._toggle_autostart)
        menu.addAction(act_autostart)

        act_shortcut = QAction("发送快捷方式到桌面", self)
        act_shortcut.triggered.connect(self.create_desktop_shortcut)
        menu.addAction(act_shortcut)

        if is_frozen_exe() and os.path.basename(sys.executable).lower() != "pcpowerwidget.exe":
            act_install = QAction("安装到本机系统...", self)
            act_install.triggered.connect(self._launch_self_installer)
            menu.addAction(act_install)

        act_reset = QAction("重置峰值与累计电量 (Wh)", self)
        act_reset.triggered.connect(self._reset_energy)
        menu.addAction(act_reset)

        menu.addSeparator()

        act_quit = QAction("退出能耗小组件", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        return menu

    def _toggle_autostart(self, checked: bool) -> None:
        ok = set_autostart_enabled(checked)
        if not ok:
            QMessageBox.warning(self, "设置失败", "无法修改开机自启注册表项，请检查系统安全软件权限。")
        self._tray.setContextMenu(self._build_context_menu())

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if not self.isVisible():
                self.showNormal()
                self.raise_()
            elif self._click_through:
                self.raise_()
            else:
                self._toggle_visibility()
        self._tray.setContextMenu(self._build_context_menu())

    def _toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.showNormal()
            self.raise_()

    def hide_to_tray(self) -> None:
        self.hide()
        self._tray.showMessage(
            "能耗监控已在后台运行",
            "点击右下角系统托盘闪电图标即可随时呼出。",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def toggle_mini_mode(self) -> None:
        self._mini_mode = not self._mini_mode
        self._apply_mode_geometry()
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            if self.x() + self.width() > avail.right():
                self.move(max(avail.left(), avail.right() - self.width() - 8), self.y())
        self._save_settings()
        self._tray.setContextMenu(self._build_context_menu())

    def toggle_always_on_top(self) -> None:
        self._always_on_top = not self._always_on_top
        self._refresh_pin_btn_style()
        self._apply_window_flags(show_after=True)
        self._save_settings()
        self._tray.setContextMenu(self._build_context_menu())

    def toggle_click_through(self) -> None:
        self._click_through = not self._click_through
        self._apply_window_flags(show_after=True)
        self._tray.setContextMenu(self._build_context_menu())
        if self._click_through:
            self._tray.showMessage(
                "已开启鼠标穿透锁定",
                "鼠标点击将直接穿透小组件；右键系统托盘闪电图标即可取消穿透。",
                QSystemTrayIcon.MessageIcon.Information,
                2800,
            )

    def set_bg_opacity(self, val: float) -> None:
        self._bg_opacity = max(0.45, min(1.0, val))
        self.update()
        self._save_settings()
        self._tray.setContextMenu(self._build_context_menu())

    def set_refresh_interval(self, ms: int) -> None:
        self._interval_ms = ms
        self._timer.setInterval(ms)
        self._save_settings()
        self._tray.setContextMenu(self._build_context_menu())

    def _reset_energy(self) -> None:
        self._monitor.reset_energy_stats()
        self._refresh_metrics()

    def _launch_self_installer(self) -> None:
        if is_frozen_exe():
            subprocess.Popen([sys.executable, "--setup"], close_fds=True)

    def create_desktop_shortcut(self) -> None:
        if is_frozen_exe():
            target = sys.executable
            work_dir = os.path.dirname(sys.executable)
            icon_loc = f"{sys.executable},0"
        else:
            app_dir = os.path.dirname(os.path.abspath(__file__))
            target = os.path.join(app_dir, "run_widget.bat")
            work_dir = app_dir
            ico = os.path.join(app_dir, "app.ico")
            icon_loc = f"{ico},0" if os.path.exists(ico) else ""

        icon_stmt = f"$lnk.IconLocation = '{icon_loc}'; " if icon_loc else ""
        ps_script = (
            "$ws = New-Object -ComObject WScript.Shell; "
            "$desk = [Environment]::GetFolderPath('Desktop'); "
            f"$lnk = $ws.CreateShortcut((Join-Path $desk '{APP_DISPLAY_NAME}.lnk')); "
            f"$lnk.TargetPath = '{target}'; "
            f"$lnk.WorkingDirectory = '{work_dir}'; "
            f"{icon_stmt}"
            "$lnk.WindowStyle = 7; "
            "$lnk.Description = '桌面实时 CPU/GPU 能耗与温度监控小组件'; "
            "$lnk.Save()"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            QMessageBox.information(self, "快捷方式已创建", f"已在桌面生成「{APP_DISPLAY_NAME}」快捷方式！")
        except Exception as e:
            QMessageBox.warning(self, "创建失败", f"创建桌面快捷方式时出错：{e}")

    def _refresh_metrics(self) -> None:
        snap: HardwareSnapshot = self._monitor.sample()

        # 1. 电源状态徽章 (兼容台式机无电池与笔记本电池)
        if snap.battery_percent is not None:
            if snap.power_plugged:
                self._power_src_badge.setText(f"⚡ AC {snap.battery_percent}%")
                self._power_src_badge.setStyleSheet(
                    "font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 8px;"
                    "background-color: rgba(52, 211, 153, 30); color: #6EE7B7;"
                )
            else:
                self._power_src_badge.setText(f"🔋 电池 {snap.battery_percent}%")
                self._power_src_badge.setStyleSheet(
                    "font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 8px;"
                    "background-color: rgba(251, 191, 36, 32); color: #FCD34D;"
                )
        else:
            self._power_src_badge.setText("⚡ 台式机电源")

        # 2. 总能耗与波形
        p_col = power_color(snap.total_power_w) if snap.has_power_sensor else QColor("#94A3B8")
        if snap.has_power_sensor:
            tot_w_str = f"{snap.total_power_w:.1f} W"
            self._peak_power_lbl.setText(f"峰值: {snap.peak_power_w:.1f} W")
            self._energy_wh_lbl.setText(f"累计: {snap.energy_wh:.3f} Wh ({format_duration(snap.session_seconds)})")
        else:
            tot_w_str = "N/A"
            self._peak_power_lbl.setText("峰值: N/A")
            self._energy_wh_lbl.setText(f"运行: {format_duration(snap.session_seconds)}")

        self._total_power_lbl.setText(tot_w_str)
        self._total_power_lbl.setStyleSheet(f"font-size: 24px; font-weight: 800; color: {p_col.name()};")

        cpu_w = snap.cpu_pkg_power_w or 0.0
        gpu_w = snap.gpu_power_w or 0.0
        if snap.gpu_is_discrete:
            self._split_bar.set_split(cpu_w, gpu_w)
            tot_split = max(0.01, cpu_w + gpu_w)
            cpu_share = int(round((cpu_w / tot_split) * 100)) if (cpu_w + gpu_w) > 0.05 else 50
            self._split_caption.setText(
                f"CPU {cpu_w:.1f}W ({cpu_share}%)  ·  GPU {gpu_w:.1f}W ({100 - cpu_share}%)"
            )
        else:
            # 核显电脑：核显功耗包含于封装总功耗中
            igpu_part = gpu_w
            cpu_rest = max(0.0, cpu_w - igpu_part)
            self._split_bar.set_split(cpu_rest if cpu_w > 0 else 1.0, igpu_part)
            if snap.cpu_pkg_power_w is not None:
                igpu_txt = f" (含核显 {igpu_part:.1f}W)" if snap.gpu_power_w is not None else ""
                self._split_caption.setText(f"处理器总封装 {cpu_w:.1f}W{igpu_txt}")
            else:
                self._split_caption.setText("当前主板未开放硬件功耗传感器")

        self._power_spark.set_color(p_col)
        self._power_spark.push_value(snap.total_power_w if snap.has_power_sensor else snap.cpu_percent)

        # 3. CPU 指标
        c_tcol = temp_color(snap.cpu_temp_c)
        cpu_temp_str = f"{snap.cpu_temp_c:.1f} °C" if snap.cpu_temp_c is not None else "N/A"
        self._cpu_temp_badge.setText(cpu_temp_str)
        self._cpu_temp_badge.setStyleSheet(
            f"font-size: 12px; font-weight: 700; padding: 2px 8px; border-radius: 8px;"
            f"background-color: rgba({c_tcol.red()}, {c_tcol.green()}, {c_tcol.blue()}, 32);"
            f"color: {c_tcol.name()};"
        )

        self._cpu_gauge.set_value(snap.cpu_percent, load_color(snap.cpu_percent))
        pkg_str = f"{snap.cpu_pkg_power_w:.1f} W" if snap.cpu_pkg_power_w is not None else "N/A"
        core_str = f"{snap.cpu_core_power_w:.1f} W" if snap.cpu_core_power_w is not None else "N/A"
        self._cpu_power_lbl.setText(f"封装: {pkg_str}   核心: {core_str}")
        self._cpu_freq_lbl.setText(f"实时睿频: {snap.cpu_freq_ghz:.2f} GHz")
        self._cpu_spark.push_value(snap.cpu_percent)

        # 4. GPU 指标
        self._gpu_title_lbl.setText(f"GPU · {snap.gpu_short_name}")
        self._gpu_title_lbl.setToolTip(snap.gpu_name)
        g_tcol = temp_color(snap.gpu_temp_c)
        gpu_temp_str = f"{snap.gpu_temp_c:.0f} °C" if snap.gpu_temp_c is not None else "N/A"
        self._gpu_temp_badge.setText(gpu_temp_str)
        self._gpu_temp_badge.setStyleSheet(
            f"font-size: 12px; font-weight: 700; padding: 2px 8px; border-radius: 8px;"
            f"background-color: rgba({g_tcol.red()}, {g_tcol.green()}, {g_tcol.blue()}, 32);"
            f"color: {g_tcol.name()};"
        )

        self._gpu_gauge.set_value(snap.gpu_percent, QColor("#A78BFA") if snap.gpu_percent < 75 else QColor("#FB7185"))
        gp_str = f"{snap.gpu_power_w:.1f} W" if snap.gpu_power_w is not None else "N/A"
        if snap.gpu_clock_mhz > 0:
            self._gpu_power_lbl.setText(f"功耗: {gp_str}   核心频率: {snap.gpu_clock_mhz} MHz")
        else:
            mode_tag = "独显引擎" if snap.gpu_is_discrete else "WDDM 引擎"
            self._gpu_power_lbl.setText(f"功耗: {gp_str}   模式: {mode_tag}")

        vram_label = "显存" if snap.gpu_is_discrete else "显存/共享"
        self._gpu_vram_lbl.setText(
            f"{vram_label}: {snap.gpu_vram_used_gb:.2f} / {snap.gpu_vram_total_gb:.1f} GB ({snap.gpu_vram_percent:.0f}%)"
        )
        self._gpu_vram_bar.set_value(snap.gpu_vram_percent, load_color(snap.gpu_vram_percent))
        self._gpu_spark.push_value(snap.gpu_percent)

        # 5. 内存与网络
        self._ram_lbl.setText(
            f"内存 {snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} GB ({snap.ram_percent:.0f}%)"
        )
        self._ram_bar.set_value(snap.ram_percent, load_color(snap.ram_percent))
        self._net_lbl.setText(
            f"↓ {format_net_speed(snap.net_down_kbps)}  ↑ {format_net_speed(snap.net_up_kbps)}"
        )

        # 6. 迷你胶囊栏同步更新
        mini_pw = f"⚡ {snap.total_power_w:.1f}W" if snap.has_power_sensor else "⚡ N/A"
        self._mini_power_lbl.setText(mini_pw)
        self._mini_power_lbl.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {p_col.name()};")
        mini_ct = f"{snap.cpu_temp_c:.0f}°C" if snap.cpu_temp_c is not None else "--°C"
        mini_gt = f"{snap.gpu_temp_c:.0f}°C" if snap.gpu_temp_c is not None else "--°C"
        self._mini_cpu_lbl.setText(f"CPU {snap.cpu_percent:.0f}% · {mini_ct}")
        self._mini_gpu_lbl.setText(f"GPU {snap.gpu_percent:.0f}% · {mini_gt}")
        self._mini_ram_lbl.setText(f"RAM {snap.ram_percent:.0f}%")

        # 7. 系统托盘悬浮提示
        self._tray.setToolTip(
            f"总计算功耗: {tot_w_str} (累计 {snap.energy_wh:.3f} Wh)\n"
            f"CPU ({snap.cpu_short_name}): {snap.cpu_percent:.0f}% | {cpu_temp_str} | {pkg_str}\n"
            f"GPU ({snap.gpu_short_name}): {snap.gpu_percent:.0f}% | {gpu_temp_str} | {gp_str}\n"
            f"内存: {snap.ram_used_gb:.1f}/{snap.ram_total_gb:.1f} GB ({snap.ram_percent:.0f}%)"
        )

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 16.0 if not self._mini_mode else 14.0

        alpha = int(round(255 * self._bg_opacity))
        grad = QLinearGradient(0, 0, 0, rect.height())
        grad.setColorAt(0.0, QColor(15, 23, 38, alpha))
        grad.setColorAt(1.0, QColor(10, 15, 28, alpha))

        p.setBrush(grad)
        p.setPen(QPen(QColor(148, 163, 184, 55), 1.2))
        p.drawRoundedRect(rect, radius, radius)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            target = event.globalPosition().toPoint() - self._drag_offset
            screen = QApplication.screenAt(event.globalPosition().toPoint()) or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                snap = 12
                if abs(target.x() - avail.left()) <= snap:
                    target.setX(avail.left() + 6)
                elif abs((target.x() + self.width()) - avail.right()) <= snap:
                    target.setX(avail.right() - self.width() - 6)
                if abs(target.y() - avail.top()) <= snap:
                    target.setY(avail.top() + 6)
                elif abs((target.y() + self.height()) - avail.bottom()) <= snap:
                    target.setY(avail.bottom() - self.height() - 6)
            self.move(target)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self._save_settings()
            event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_mini_mode()
            event.accept()

    def contextMenuEvent(self, event) -> None:
        menu = self._build_context_menu()
        menu.exec(event.globalPos())

    def quit_app(self) -> None:
        self._timer.stop()
        self._save_settings()
        self._tray.hide()
        self._monitor.close()
        QApplication.quit()

    def closeEvent(self, event) -> None:
        self.quit_app()
        event.accept()


def _acquire_single_instance_mutex():
    """使用 Windows 命名互斥体防止重复双击打开多个重叠小组件"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex_handle = kernel32.CreateMutexW(None, False, "Local\\PCPowerWidget_SingleInstance_Mutex_v1")
    already_exists = (ctypes.get_last_error() == 183)  # ERROR_ALREADY_EXISTS
    return mutex_handle, already_exists


def main() -> None:
    if "--self-test" in sys.argv:
        idx = sys.argv.index("--self-test")
        report_path = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "selftest.json"
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
        w = DesktopPowerWidget()
        w.show()
        from installer import InstallerWindow
        inst = InstallerWindow()
        inst.show()

        def finish_test():
            w._refresh_metrics()
            snap = w._monitor.sample()
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "ok": True,
                        "frozen": is_frozen_exe(),
                        "exe": sys.executable,
                        "cpu": snap.cpu_short_name,
                        "gpu": snap.gpu_short_name,
                        "total_w": round(snap.total_power_w, 2),
                    },
                    f,
                    ensure_ascii=False,
                )
            inst.close()
            w.quit_app()

        QTimer.singleShot(800, finish_test)
        sys.exit(app.exec())

    exe_name = os.path.basename(sys.executable).lower()
    if "--uninstall" in sys.argv:
        from installer import run_uninstall_wizard
        sys.exit(run_uninstall_wizard())

    if "--setup" in sys.argv or (is_frozen_exe() and ("setup" in exe_name or "安装" in exe_name)):
        from installer import run_setup_wizard
        sys.exit(run_setup_wizard())

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    _mutex, already_running = _acquire_single_instance_mutex()
    if already_running and "--allow-multi" not in sys.argv:
        QMessageBox.information(
            None,
            APP_DISPLAY_NAME,
            "「电脑能耗监控」已经在桌面或右下角系统托盘中运行啦！\n点击系统托盘闪电图标即可呼出。",
        )
        sys.exit(0)

    widget = DesktopPowerWidget()
    widget.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
