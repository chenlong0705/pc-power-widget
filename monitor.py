# -*- coding: utf-8 -*-
"""
跨电脑通用硬件能耗、温度与性能实时采集引擎
架构特性：
1. Windows 原生 pdh.dll 读取 Intel/AMD RAPL 能耗计 (PKG / Core PP0 / iGPU PP1 / DRAM) 及 Power Meter；
2. 高精度 ACPI 热区温度传感器自动发现；
3. NVIDIA 独显优先使用原生 nvml.dll (零子进程读取功耗、温度、显存、频率、负载)；
4. 无 NVIDIA 独显的其他电脑 (AMD 显卡 / Intel 核显轻薄本 / 台式机) 自动回退至 Windows WDDM GPU 性能计数器 + 注册表显卡识别 (若为 Intel 核显本还自动关联 RAPL PP1 核显功耗!)；
5. 无需管理员权限，无任何 cmd 黑框闪烁。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import re
import time
from typing import Dict, List, Optional, Tuple
import winreg

import psutil


PDH_FMT_DOUBLE = 0x00000200


class PDH_FMT_COUNTERVALUE_DOUBLE(ctypes.Structure):
    _fields_ = [
        ("CStatus", wintypes.DWORD),
        ("doubleValue", ctypes.c_double),
    ]


class NVMLUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]


class NVMLMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


@dataclass
class HardwareSnapshot:
    timestamp: float
    # CPU
    cpu_name: str
    cpu_short_name: str
    cpu_percent: float
    cpu_freq_ghz: float
    cpu_temp_c: Optional[float]
    cpu_pkg_power_w: Optional[float]
    cpu_core_power_w: Optional[float]
    cpu_dram_power_w: Optional[float]
    # GPU
    gpu_available: bool
    gpu_is_discrete: bool
    gpu_name: str
    gpu_short_name: str
    gpu_percent: float
    gpu_mem_ctrl_percent: float
    gpu_temp_c: Optional[float]
    gpu_power_w: Optional[float]
    gpu_vram_used_gb: float
    gpu_vram_total_gb: float
    gpu_vram_percent: float
    gpu_clock_mhz: int
    gpu_mem_clock_mhz: int
    # RAM & Network & Battery
    ram_used_gb: float
    ram_total_gb: float
    ram_percent: float
    net_up_kbps: float
    net_down_kbps: float
    battery_percent: Optional[int]
    power_plugged: Optional[bool]
    # Power Summary
    has_power_sensor: bool
    total_power_w: float
    peak_power_w: float
    energy_wh: float
    session_seconds: float


def _shorten_cpu_name(full_name: str) -> str:
    name = full_name.strip()
    m = re.search(
        r"(i[3579]-\d{4,5}[A-Za-z0-9]*|Core\s+Ultra\s+\d+\s+\w+|Ryzen\s+[3579]\s+\w+|EPYC\s+\w+|Xeon\s+\S+)",
        name,
        re.I,
    )
    if m:
        return " ".join(m.group(1).split())
    for token in ["(R)", "(TM)", "11th Gen", "12th Gen", "13th Gen", "14th Gen", "Intel", "AMD", "Core", "Processor"]:
        name = name.replace(token, "")
    cleaned = " ".join(name.split())
    return cleaned[:24] if cleaned else "CPU"


def _shorten_gpu_name(full_name: str) -> str:
    name = full_name.strip()
    for token in ["NVIDIA", "GeForce", "AMD", "(R)", "(TM)", "Graphics", "GPU"]:
        name = name.replace(token, "")
    cleaned = " ".join(name.split())
    return cleaned[:26] if cleaned else "GPU"


def _read_cpu_registry_name() -> str:
    try:
        key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(val).strip()
    except Exception:
        return "Processor"


def _detect_registry_gpu() -> Tuple[str, float]:
    """从注册表读取非虚拟显卡名称与显存大小 (GB)，用于 AMD / Intel 显卡电脑回退识别。"""
    class_key = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    virtual_keywords = ("oray", "gameviewer", "parsec", "virtual", "basic", "indirect", "rdp", "spacedesk", "amyuni")
    candidates: List[Tuple[int, str, float]] = []

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_key) as root:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, idx)
                    idx += 1
                except OSError:
                    break
                if not sub_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, sub_name) as sub:
                        desc, _ = winreg.QueryValueEx(sub, "DriverDesc")
                        desc_str = str(desc).strip()
                        if not desc_str:
                            continue
                        low = desc_str.lower()
                        if any(vk in low for vk in virtual_keywords):
                            continue

                        vram_bytes = 0
                        for mem_key in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                mv, _ = winreg.QueryValueEx(sub, mem_key)
                                if isinstance(mv, int) and mv > 0:
                                    vram_bytes = mv
                                    break
                                if isinstance(mv, (bytes, bytearray)) and len(mv) in (4, 8):
                                    vram_bytes = int.from_bytes(mv, "little", signed=False)
                                    if vram_bytes > 0:
                                        break
                            except OSError:
                                continue

                        # 优先级评分：独显 > Arc/Radeon 核显 > UHD 核显
                        score = 1
                        if any(k in low for k in ("rtx", "gtx", "rx ", "radeon rx", "arc")):
                            score = 3
                        elif "radeon" in low or "iris" in low:
                            score = 2
                        candidates.append((score, desc_str, vram_bytes / (1024.0 ** 3)))
                except OSError:
                    continue
    except Exception:
        pass

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[2]), reverse=True)
        _, best_name, best_vram_gb = candidates[0]
        return best_name, best_vram_gb
    return "集成显卡", 0.0


class WinPdhReader:
    """Windows 原生 pdh.dll 硬件传感器采集器（支持跨机器自动发现与优雅降级）"""

    def __init__(self, enable_wddm_gpu: bool = False) -> None:
        self._pdh = None
        self._hquery = wintypes.HANDLE()
        self._energy_counters: Dict[str, wintypes.HANDLE] = {}
        self._power_meter_counters: List[wintypes.HANDLE] = []
        self._thermal_counters: List[Tuple[str, wintypes.HANDLE]] = []
        self._cpu_freq_counter: Optional[wintypes.HANDLE] = None
        self._cpu_perf_counter: Optional[wintypes.HANDLE] = None
        self._cpu_util_counter: Optional[wintypes.HANDLE] = None

        # WDDM 通用 GPU 计数器 (仅当无 NVIDIA NVML 时启用，兼容 AMD / Intel 显卡)
        self._enable_wddm_gpu = enable_wddm_gpu
        self._wddm_engine_counters: Dict[str, List[wintypes.HANDLE]] = {}
        self._wddm_vram_dedicated: List[wintypes.HANDLE] = []
        self._wddm_vram_shared: List[wintypes.HANDLE] = []
        self._last_wddm_rescan = 0.0

        self._initialized = False
        self._init_pdh()

    def _expand_wildcard(self, wildcard_path: str) -> List[str]:
        if not self._pdh:
            return []
        size = wintypes.DWORD(0)
        self._pdh.PdhExpandWildCardPathW(None, wildcard_path, None, ctypes.byref(size), 0)
        if size.value == 0:
            return []
        buf = (ctypes.c_wchar * size.value)()
        res = self._pdh.PdhExpandWildCardPathW(None, wildcard_path, buf, ctypes.byref(size), 0)
        if res != 0:
            return []
        raw = ctypes.wstring_at(buf, size.value)
        return [p for p in raw.split("\x00") if p]

    def _add_counter(self, path: str, english: bool = True) -> Optional[wintypes.HANDLE]:
        if not self._pdh or not self._hquery:
            return None
        hc = wintypes.HANDLE()
        if english and hasattr(self._pdh, "PdhAddEnglishCounterW"):
            if self._pdh.PdhAddEnglishCounterW(self._hquery, path, 0, ctypes.byref(hc)) == 0:
                return hc
        if self._pdh.PdhAddCounterW(self._hquery, path, 0, ctypes.byref(hc)) == 0:
            return hc
        return None

    def _init_wddm_gpu_counters(self) -> None:
        """为非 NVIDIA 显卡 (AMD Radeon / Intel 核显或独显) 注册 WDDM 引擎占用与显存计数器"""
        if not self._enable_wddm_gpu or not self._pdh:
            return

        for group in self._wddm_engine_counters.values():
            for hc in group:
                try:
                    self._pdh.PdhRemoveCounter(hc)
                except Exception:
                    pass
        self._wddm_engine_counters.clear()

        # 只关注核心 GPU 引擎类型，避免句柄过多
        target_types = ("engtype_3D", "engtype_Compute", "engtype_VideoDecode", "engtype_Copy")
        for eng_type in target_types:
            handles: List[wintypes.HANDLE] = []
            for path in self._expand_wildcard(rf"\GPU Engine(*{eng_type})\Utilization Percentage"):
                hc = self._add_counter(path, english=False)
                if hc:
                    handles.append(hc)
            if handles:
                self._wddm_engine_counters[eng_type] = handles

        if not self._wddm_vram_dedicated:
            for path in self._expand_wildcard(r"\GPU Adapter Memory(*)\Dedicated Usage"):
                hc = self._add_counter(path, english=False)
                if hc:
                    self._wddm_vram_dedicated.append(hc)
            for path in self._expand_wildcard(r"\GPU Adapter Memory(*)\Shared Usage"):
                hc = self._add_counter(path, english=False)
                if hc:
                    self._wddm_vram_shared.append(hc)

        self._last_wddm_rescan = time.monotonic()

    def _init_pdh(self) -> None:
        try:
            self._pdh = ctypes.WinDLL("pdh.dll")
            if self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._hquery)) != 0:
                return

            # 1. 自动发现 Energy Meter (Intel/AMD RAPL 功耗传感器, 单位 mW)
            for path in self._expand_wildcard(r"\Energy Meter(*)\Power"):
                m = re.search(r"Energy Meter\(([^)]+)\)", path, re.I)
                inst = m.group(1) if m else path
                hc = self._add_counter(path, english=False)
                if hc:
                    self._energy_counters[inst] = hc

            # 备用 Power Meter (部分台式机/工作站主板提供)
            if not self._energy_counters:
                for path in self._expand_wildcard(r"\Power Meter(*)\Power"):
                    if "(_Total)" in path:
                        hc = self._add_counter(path, english=False)
                        if hc:
                            self._power_meter_counters.append(hc)

            # 2. 自动发现 Thermal Zone 高精度温度传感器
            for path in self._expand_wildcard(r"\Thermal Zone Information(*)\High Precision Temperature"):
                hc = self._add_counter(path, english=False)
                if hc:
                    self._thermal_counters.append((path, hc))

            if not self._thermal_counters:
                for path in self._expand_wildcard(r"\Thermal Zone Information(*)\Temperature"):
                    hc = self._add_counter(path, english=False)
                    if hc:
                        self._thermal_counters.append((path, hc))

            # 3. CPU 真实频率与利用率 (使用 EnglishCounter 确保多语言 Windows 100% 兼容)
            self._cpu_freq_counter = self._add_counter(
                r"\Processor Information(_Total)\Processor Frequency", english=True
            )
            self._cpu_perf_counter = self._add_counter(
                r"\Processor Information(_Total)\% Processor Performance", english=True
            )
            self._cpu_util_counter = self._add_counter(
                r"\Processor Information(_Total)\% Processor Utility", english=True
            )

            # 4. 可选：WDDM 通用 GPU 引擎计数器
            if self._enable_wddm_gpu:
                self._init_wddm_gpu_counters()

            self._pdh.PdhCollectQueryData(self._hquery)
            self._initialized = True
        except Exception:
            self._initialized = False

    def _read_double(self, hc: Optional[wintypes.HANDLE]) -> Optional[float]:
        if not self._initialized or not hc:
            return None
        val = PDH_FMT_COUNTERVALUE_DOUBLE()
        ctype = wintypes.DWORD()
        res = self._pdh.PdhGetFormattedCounterValue(
            hc, PDH_FMT_DOUBLE, ctypes.byref(ctype), ctypes.byref(val)
        )
        if res == 0 and val.CStatus == 0:
            return float(val.doubleValue)
        return None

    def collect(self) -> Dict[str, Optional[float]]:
        out: Dict[str, Optional[float]] = {
            "cpu_pkg_w": None,
            "cpu_core_w": None,
            "cpu_igpu_w": None,
            "cpu_dram_w": None,
            "cpu_temp_c": None,
            "cpu_freq_ghz": None,
            "cpu_util_pct": None,
            "wddm_gpu_pct": None,
            "wddm_vram_gb": None,
        }
        if not self._initialized:
            return out

        # 若启用了 WDDM GPU 监控，每 20 秒刷新一次动态进程引擎句柄
        if self._enable_wddm_gpu and (time.monotonic() - self._last_wddm_rescan > 20.0):
            self._init_wddm_gpu_counters()

        try:
            self._pdh.PdhCollectQueryData(self._hquery)
        except Exception:
            return out

        # 解析 RAPL / Energy Meter 功耗 (mW -> W)
        pkg_w = None
        core_w = None
        igpu_w = None
        dram_w = None
        fallback_non_total: List[float] = []

        for inst, hc in self._energy_counters.items():
            mw = self._read_double(hc)
            if mw is None or mw < 0:
                continue
            watts = mw / 1000.0
            upper = inst.upper()
            if upper == "_TOTAL":
                continue
            if upper.endswith("_PKG") or upper == "PKG":
                pkg_w = (pkg_w or 0.0) + watts
            elif "PP0" in upper or upper.endswith("_CORE"):
                core_w = (core_w or 0.0) + watts
            elif "PP1" in upper or upper.endswith("_IGPU") or upper.endswith("_GFX"):
                igpu_w = (igpu_w or 0.0) + watts
            elif "DRAM" in upper or upper.endswith("_MEM"):
                dram_w = (dram_w or 0.0) + watts
            else:
                fallback_non_total.append(watts)

        if pkg_w is None and fallback_non_total:
            pkg_w = sum(fallback_non_total)

        if pkg_w is None and self._power_meter_counters:
            pm_vals = [self._read_double(hc) for hc in self._power_meter_counters]
            valid_pm = [v / 1000.0 for v in pm_vals if v is not None and v > 0]
            if valid_pm:
                pkg_w = sum(valid_pm)

        out["cpu_pkg_w"] = pkg_w
        out["cpu_core_w"] = core_w
        out["cpu_igpu_w"] = igpu_w
        out["cpu_dram_w"] = dram_w

        # 解析温度 (0.1 K 或 1 K -> °C)
        temps_c: List[float] = []
        for path, hc in self._thermal_counters:
            raw = self._read_double(hc)
            if raw is None or raw <= 0:
                continue
            kelvin = raw / 10.0 if ("High Precision" in path or raw > 1000) else raw
            celsius = kelvin - 273.15
            if 5.0 <= celsius <= 125.0:
                temps_c.append(celsius)

        if temps_c:
            out["cpu_temp_c"] = max(temps_c)

        # 解析真实睿频与利用率
        base_mhz = self._read_double(self._cpu_freq_counter)
        perf_pct = self._read_double(self._cpu_perf_counter)
        if base_mhz and base_mhz > 0:
            ratio = (perf_pct / 100.0) if (perf_pct and perf_pct > 0) else 1.0
            out["cpu_freq_ghz"] = (base_mhz * ratio) / 1000.0

        util_pct = self._read_double(self._cpu_util_counter)
        if util_pct is not None and util_pct >= 0:
            out["cpu_util_pct"] = min(100.0, max(0.0, util_pct))

        # 解析 WDDM 通用 GPU 负载与显存 (与任务管理器一致：取各引擎组之和的最大值)
        if self._enable_wddm_gpu:
            max_eng_sum = 0.0
            for handles in self._wddm_engine_counters.values():
                s = 0.0
                for hc in handles:
                    v = self._read_double(hc)
                    if v is not None and v > 0:
                        s += v
                if s > max_eng_sum:
                    max_eng_sum = s
            out["wddm_gpu_pct"] = min(100.0, max(0.0, max_eng_sum))

            ded_bytes = max(
                [self._read_double(hc) or 0.0 for hc in self._wddm_vram_dedicated],
                default=0.0,
            )
            shr_bytes = max(
                [self._read_double(hc) or 0.0 for hc in self._wddm_vram_shared],
                default=0.0,
            )
            used_bytes = ded_bytes if ded_bytes > 64 * 1024 * 1024 else (ded_bytes + shr_bytes)
            out["wddm_vram_gb"] = used_bytes / (1024.0 ** 3)

        return out

    def close(self) -> None:
        if self._initialized and self._pdh and self._hquery:
            try:
                self._pdh.PdhCloseQuery(self._hquery)
            except Exception:
                pass
            self._initialized = False


class NvmlGpuReader:
    """直接通过 nvml.dll 读取 NVIDIA GPU 实时能耗、温度、显存、频率与占用率"""

    def __init__(self) -> None:
        self._nvml = None
        self._handle = ctypes.c_void_p()
        self.available = False
        self.full_name = ""
        self.short_name = "GPU"
        self._init_nvml()

    def _init_nvml(self) -> None:
        candidates = [
            os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "nvml.dll"),
            r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
        ]
        for dll_path in candidates:
            if os.path.exists(dll_path):
                try:
                    lib = ctypes.CDLL(dll_path)
                    if lib.nvmlInit_v2() == 0:
                        self._nvml = lib
                        break
                except Exception:
                    continue

        if not self._nvml:
            return

        try:
            if self._nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self._handle)) == 0:
                buf = ctypes.create_string_buffer(96)
                if self._nvml.nvmlDeviceGetName(self._handle, buf, 96) == 0:
                    self.full_name = buf.value.decode("utf-8", errors="ignore").strip()
                    self.short_name = _shorten_gpu_name(self.full_name)
                self.available = True
        except Exception:
            self.available = False

    def collect(self) -> Dict[str, Optional[float]]:
        data: Dict[str, Optional[float]] = {
            "gpu_pct": 0.0,
            "mem_ctrl_pct": 0.0,
            "temp_c": None,
            "power_w": None,
            "vram_used_gb": 0.0,
            "vram_total_gb": 0.0,
            "vram_pct": 0.0,
            "clock_mhz": 0,
            "mem_clock_mhz": 0,
        }
        if not self.available or not self._nvml:
            return data

        try:
            util = NVMLUtilization()
            if self._nvml.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util)) == 0:
                data["gpu_pct"] = float(util.gpu)
                data["mem_ctrl_pct"] = float(util.memory)
        except Exception:
            pass

        try:
            mem = NVMLMemory()
            if self._nvml.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem)) == 0 and mem.total > 0:
                data["vram_used_gb"] = mem.used / (1024.0 ** 3)
                data["vram_total_gb"] = mem.total / (1024.0 ** 3)
                data["vram_pct"] = (mem.used / mem.total) * 100.0
        except Exception:
            pass

        try:
            temp = ctypes.c_uint()
            if self._nvml.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(temp)) == 0:
                data["temp_c"] = float(temp.value)
        except Exception:
            pass

        try:
            power_mw = ctypes.c_uint()
            if self._nvml.nvmlDeviceGetPowerUsage(self._handle, ctypes.byref(power_mw)) == 0:
                data["power_w"] = power_mw.value / 1000.0
        except Exception:
            pass

        try:
            clk = ctypes.c_uint()
            if self._nvml.nvmlDeviceGetClockInfo(self._handle, 0, ctypes.byref(clk)) == 0:
                data["clock_mhz"] = int(clk.value)
            mclk = ctypes.c_uint()
            if self._nvml.nvmlDeviceGetClockInfo(self._handle, 2, ctypes.byref(mclk)) == 0:
                data["mem_clock_mhz"] = int(mclk.value)
        except Exception:
            pass

        return data

    def close(self) -> None:
        if self._nvml:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml = None


class SystemTelemetryMonitor:
    """整合 CPU、GPU (NVML 独显 + WDDM 通用显卡双引擎)、内存、网络、电池与累计电能统计"""

    def __init__(self) -> None:
        self.cpu_full_name = _read_cpu_registry_name()
        self.cpu_short_name = _shorten_cpu_name(self.cpu_full_name)

        self._gpu = NvmlGpuReader()
        # 若当前电脑无 NVIDIA 独显，自动开启 WDDM 通用显卡引擎以支持 AMD / Intel 电脑
        self._pdh = WinPdhReader(enable_wddm_gpu=not self._gpu.available)

        if not self._gpu.available:
            self._fallback_gpu_name, self._fallback_vram_gb = _detect_registry_gpu()
            self._fallback_gpu_short = _shorten_gpu_name(self._fallback_gpu_name)
        else:
            self._fallback_gpu_name = ""
            self._fallback_vram_gb = 0.0
            self._fallback_gpu_short = "GPU"

        psutil.cpu_percent(interval=None)
        net = psutil.net_io_counters()
        self._last_net_sent = net.bytes_sent if net else 0
        self._last_net_recv = net.bytes_recv if net else 0

        now = time.monotonic()
        self._start_time = now
        self._last_sample_time = now
        self._peak_power_w = 0.0
        self._energy_wh = 0.0

    def reset_energy_stats(self) -> None:
        now = time.monotonic()
        self._start_time = now
        self._last_sample_time = now
        self._peak_power_w = 0.0
        self._energy_wh = 0.0

    def sample(self) -> HardwareSnapshot:
        now = time.monotonic()
        dt = max(0.001, now - self._last_sample_time)
        self._last_sample_time = now

        pdh_data = self._pdh.collect()

        # CPU 占用与睿频
        ps_cpu = psutil.cpu_percent(interval=None)
        cpu_pct = pdh_data["cpu_util_pct"] if pdh_data["cpu_util_pct"] is not None else ps_cpu

        cpu_freq_ghz = pdh_data["cpu_freq_ghz"]
        if cpu_freq_ghz is None:
            freq = psutil.cpu_freq()
            cpu_freq_ghz = (freq.current / 1000.0) if freq and freq.current else 0.0

        # 内存
        vm = psutil.virtual_memory()
        ram_used_gb = vm.used / (1024.0 ** 3)
        ram_total_gb = vm.total / (1024.0 ** 3)
        ram_pct = float(vm.percent)

        # 网络
        net = psutil.net_io_counters()
        if net:
            up_kbps = max(0.0, (net.bytes_sent - self._last_net_sent) / 1024.0 / dt)
            down_kbps = max(0.0, (net.bytes_recv - self._last_net_recv) / 1024.0 / dt)
            self._last_net_sent = net.bytes_sent
            self._last_net_recv = net.bytes_recv
        else:
            up_kbps = 0.0
            down_kbps = 0.0

        # 电池与电源
        batt = psutil.sensors_battery()
        batt_pct = int(round(batt.percent)) if batt and batt.percent is not None else None
        plugged = bool(batt.power_plugged) if batt and batt.power_plugged is not None else None

        cpu_pkg_w = pdh_data["cpu_pkg_w"]
        cpu_core_w = pdh_data["cpu_core_w"]
        cpu_dram_w = pdh_data["cpu_dram_w"]

        # GPU 指标：优先 NVIDIA NVML，否则使用 WDDM + RAPL PP1 核显功耗
        if self._gpu.available:
            gpu_data = self._gpu.collect()
            gpu_is_discrete = True
            gpu_name = self._gpu.full_name
            gpu_short = self._gpu.short_name
            gpu_pct = float(gpu_data["gpu_pct"] or 0.0)
            gpu_mem_ctrl_pct = float(gpu_data["mem_ctrl_pct"] or 0.0)
            gpu_temp_c = gpu_data["temp_c"]
            gpu_w = gpu_data["power_w"]
            vram_used = float(gpu_data["vram_used_gb"] or 0.0)
            vram_tot = float(gpu_data["vram_total_gb"] or 0.0)
            vram_pct = float(gpu_data["vram_pct"] or 0.0)
            gpu_clk = int(gpu_data["clock_mhz"] or 0)
            gpu_mclk = int(gpu_data["mem_clock_mhz"] or 0)

            has_power = (cpu_pkg_w is not None) or (gpu_w is not None)
            total_w = (cpu_pkg_w or 0.0) + (cpu_dram_w or 0.0) + (gpu_w or 0.0)
        else:
            gpu_is_discrete = False
            gpu_name = self._fallback_gpu_name
            gpu_short = self._fallback_gpu_short
            gpu_pct = float(pdh_data["wddm_gpu_pct"] or 0.0)
            gpu_mem_ctrl_pct = 0.0
            gpu_temp_c = pdh_data["cpu_temp_c"]  # 核显与 CPU 同封装热区
            gpu_w = pdh_data["cpu_igpu_w"]       # Intel RAPL PP1 核显实时功耗 (若有)
            vram_used = float(pdh_data["wddm_vram_gb"] or 0.0)
            # 若注册表无专用显存大小 (共享内存核显)，则以物理内存一半作为共享显存上限
            vram_tot = self._fallback_vram_gb if self._fallback_vram_gb >= 0.5 else (ram_total_gb * 0.5)
            vram_pct = min(100.0, (vram_used / vram_tot * 100.0)) if vram_tot > 0 else 0.0
            gpu_clk = 0
            gpu_mclk = 0

            # 注意：Intel 核显 PP1 功耗已包含在 CPU PKG 封装功耗内，不能重复相加
            has_power = (cpu_pkg_w is not None) or (gpu_w is not None)
            base_pkg = cpu_pkg_w if cpu_pkg_w is not None else (gpu_w or 0.0)
            total_w = base_pkg + (cpu_dram_w or 0.0)

        if total_w > self._peak_power_w:
            self._peak_power_w = total_w

        if has_power and dt < 30.0:
            self._energy_wh += total_w * (dt / 3600.0)

        return HardwareSnapshot(
            timestamp=time.time(),
            cpu_name=self.cpu_full_name,
            cpu_short_name=self.cpu_short_name,
            cpu_percent=float(cpu_pct),
            cpu_freq_ghz=float(cpu_freq_ghz),
            cpu_temp_c=pdh_data["cpu_temp_c"],
            cpu_pkg_power_w=cpu_pkg_w,
            cpu_core_power_w=cpu_core_w,
            cpu_dram_power_w=cpu_dram_w,
            gpu_available=True,
            gpu_is_discrete=gpu_is_discrete,
            gpu_name=gpu_name,
            gpu_short_name=gpu_short,
            gpu_percent=gpu_pct,
            gpu_mem_ctrl_percent=gpu_mem_ctrl_pct,
            gpu_temp_c=gpu_temp_c,
            gpu_power_w=gpu_w,
            gpu_vram_used_gb=vram_used,
            gpu_vram_total_gb=vram_tot,
            gpu_vram_percent=vram_pct,
            gpu_clock_mhz=gpu_clk,
            gpu_mem_clock_mhz=gpu_mclk,
            ram_used_gb=ram_used_gb,
            ram_total_gb=ram_total_gb,
            ram_percent=ram_pct,
            net_up_kbps=up_kbps,
            net_down_kbps=down_kbps,
            battery_percent=batt_pct,
            power_plugged=plugged,
            has_power_sensor=has_power,
            total_power_w=total_w,
            peak_power_w=self._peak_power_w,
            energy_wh=self._energy_wh,
            session_seconds=now - self._start_time,
        )

    def close(self) -> None:
        self._pdh.close()
        self._gpu.close()
