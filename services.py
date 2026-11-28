# -*- coding: utf-8 -*-
"""Aris 桌宠 —— 后台服务线程：天气 / 系统状态 / 任务感知。"""
import json
import os
import re
import subprocess
import time

import psutil
import requests
from PyQt5.QtCore import QThread, pyqtSignal

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

WMO_DESC = {
    0: "晴", 1: "多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    80: "阵雨", 81: "阵雨", 82: "强阵雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "霰", 85: "阵雪", 86: "阵雪",
    95: "雷雨", 96: "雷雨", 99: "雷雨",
}


def code_kind(code):
    """WMO 天气代码 → 六类之一：sunny/cloudy/fog/rain/snow/thunder。"""
    if code == 0:
        return "sunny"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "thunder"
    if code >= 51:
        return "rain"
    return "cloudy"


def code_desc(code):
    return WMO_DESC.get(int(code), "多云")


def detect_city_by_ip():
    """IP 定位，返回 (城市名, lat, lon)；失败返回 ("", None, None)。"""
    try:
        r = requests.get(
            "http://ip-api.com/json/?lang=zh-CN&fields=status,city,lat,lon", timeout=6
        ).json()
        if r.get("status") == "success" and r.get("city"):
            return str(r["city"]).strip(), r.get("lat"), r.get("lon")
    except Exception:
        pass
    try:
        r = requests.get("https://api.ip.sb/geoip?lang=zh", timeout=6).json()
        if r.get("city"):
            return str(r["city"]).strip(), r.get("latitude"), r.get("longitude")
    except Exception:
        pass
    return "", None, None


def fetch_weather(city="", lat=None, lon=None):
    """open-meteo：有经纬度直接取预报，否则按城市名地理编码。失败返回 None。"""
    if lat is None or lon is None:
        if not city:
            return None
        g = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "zh", "format": "json"},
            timeout=8,
        ).json()
        results = g.get("results") or []
        if not results:
            return None
        lat, lon = results[0]["latitude"], results[0]["longitude"]
        name = results[0].get("name", city)
    else:
        name = city or "当前位置"
    f = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat, "longitude": lon,
            "current": "temperature_2m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min",
            "timezone": "auto", "forecast_days": 3,
        },
        timeout=8,
    ).json()
    cur = f.get("current", {})
    daily = f.get("daily", {})
    days = []
    for i, date in enumerate(daily.get("time", [])[:3]):
        wc = int(daily["weather_code"][i])
        days.append({
            "date": date,
            "kind": code_kind(wc),
            "desc": code_desc(wc),
            "max": round(daily["temperature_2m_max"][i]),
            "min": round(daily["temperature_2m_min"][i]),
        })
    cc = int(cur.get("weather_code", 3))
    return {
        "city": name,
        "temp": round(cur.get("temperature_2m", 0)),
        "kind": code_kind(cc),
        "desc": code_desc(cc),
        "daily": days,
    }


class WeatherWorker(QThread):
    """15 分钟一轮刷新天气；城市为空时自动按 IP 定位。wake() 可立即触发。"""
    weather = pyqtSignal(dict)

    def __init__(self, city=""):
        super().__init__()
        self.city = city
        self._lat = None
        self._lon = None
        self._stop = False
        self._wake = False

    def wake(self):
        self._wake = True

    def set_location(self, city):
        """设置里改城市：清掉缓存的经纬度并立即重取。"""
        self.city = city
        self._lat = None
        self._lon = None
        self.wake()

    def stop(self):
        self._stop = True

    def run(self):
        while not self._stop:
            data = None
            try:
                if not self.city:
                    self.city, self._lat, self._lon = detect_city_by_ip()
                data = fetch_weather(self.city, self._lat, self._lon)
            except Exception:
                data = None
            if data:
                self.weather.emit(data)
            # 成功 → 15 分钟一轮；失败（含首次拉取偶发超时）→ 60 秒即重试
            wait = 900 if data else 60
            for _ in range(wait):
                if self._stop or self._wake:
                    break
                time.sleep(1)
            self._wake = False


class SysWorker(QThread):
    """2 秒一轮采集 CPU / 内存 / 磁盘 / 网络。

    每项指标独立容错：某一项在当前系统上不可用时只跳过该项，
    不影响其余数据，也保证界面始终能拿到可用信息。
    """
    stats = pyqtSignal(dict)

    def __init__(self, err_log=None):
        super().__init__()
        self._stop = False
        self._last_net = None
        self._last_t = None
        self._last_disk_path = None
        self.err_log = err_log
        self.errors = {}

    def _note(self, key, exc):
        """记录一次失败（同一项只记一次，避免刷屏）。"""
        if key in self.errors:
            return
        self.errors[key] = "%s: %s" % (type(exc).__name__, exc)
        if self.err_log:
            try:
                with open(self.err_log, "a", encoding="utf-8") as f:
                    f.write("[%s] 系统状态读取失败 %s -> %s\n" % (
                        time.strftime("%Y-%m-%d %H:%M:%S"), key, self.errors[key]))
            except OSError:
                pass

    def _disk_percent(self):
        """系统盘使用率：先试 SystemDrive，再试系统盘根目录。"""
        for path in (os.environ.get("SystemDrive", "C:") + os.sep,
                     os.path.abspath(os.sep), "C:" + os.sep):
            try:
                if not path or not os.path.exists(path):
                    continue
                pct = psutil.disk_usage(path).percent
                self._last_disk_path = path
                return pct
            except Exception as e:
                self._note("disk", e)
        return 0.0

    def run(self):
        try:
            psutil.cpu_percent(None)      # 预热，避免首帧恒为 0
        except Exception as e:
            self._note("cpu", e)
        while not self._stop:
            d = {"ok": True}
            try:
                vm = psutil.virtual_memory()
                d["mem"] = vm.percent
                d["mem_used"] = vm.used
                d["mem_total"] = vm.total
            except Exception as e:
                self._note("mem", e)
                d["mem"] = 0.0
                d["mem_used"] = 0
                d["mem_total"] = 0
            try:
                d["cpu"] = psutil.cpu_percent(None)
            except Exception as e:
                self._note("cpu", e)
                d["cpu"] = 0.0
            try:
                d["swap"] = psutil.swap_memory().percent
            except Exception as e:
                self._note("swap", e)
                d["swap"] = 0.0
            d["disk"] = self._disk_percent()
            try:
                io_c = psutil.net_io_counters()
                now = time.time()
                if io_c is not None and self._last_net is not None and \
                        self._last_t and now > self._last_t:
                    dt = now - self._last_t
                    d["net_sent"] = max(0.0, (io_c.bytes_sent - self._last_net.bytes_sent) / dt / 1024)
                    d["net_recv"] = max(0.0, (io_c.bytes_recv - self._last_net.bytes_recv) / dt / 1024)
                else:
                    d["net_sent"] = d["net_recv"] = 0.0
                self._last_net, self._last_t = io_c, now
            except Exception as e:
                self._note("net", e)
                d["net_sent"] = d["net_recv"] = 0.0
            try:
                d["boot"] = psutil.boot_time()
            except Exception as e:
                self._note("boot", e)
                d["boot"] = 0
            d["errors"] = dict(self.errors)
            self.stats.emit(d)
            for _ in range(20):
                if self._stop:
                    break
                time.sleep(0.1)


class TaskWorker(QThread):
    """3 秒轮询本机进程，按 (进程名 + 工作目录) 聚合成任务；结束写历史。"""
    tasks_changed = pyqtSignal(list)      # 进行中任务摘要
    task_done = pyqtSignal(dict)          # 完成归档
    context_ready = pyqtSignal(dict)      # {"key","name","ctx"}

    def __init__(self, cfg, data_dir, app_dir=""):
        super().__init__()
        self.cfg = cfg                    # 引用主配置 dict，设置变更即时生效
        self.history_path = os.path.join(data_dir, "history.jsonl")
        self.app_dir = os.path.normcase(os.path.abspath(app_dir)) if app_dir else ""
        self._stop = False
        self.groups = {}
        # cpu_percent(None) 必须在同一个 Process 对象上跨采样调用；每轮重新
        # 创建对象会让结果长期停留在 0。这里按 PID 缓存，进程消失后清理。
        self._cpu_procs = {}

    def stop(self):
        self._stop = True

    # ---------- 主循环 ----------
    def run(self):
        while not self._stop:
            t0 = time.time()
            try:
                self._poll()
            except Exception:
                pass
            self._pause(max(0.3, 3.0 - (time.time() - t0)))

    def _pause(self, sec):
        end = time.time() + sec
        while not self._stop and time.time() < end:
            time.sleep(min(0.2, max(0.01, end - time.time())))

    def _watch_keywords(self):
        raw = self.cfg.get("watch_processes", [])
        if isinstance(raw, str):
            raw = re.split(r"[,，;；\s]+", raw)
        return [w.strip().lower() for w in raw if w and w.strip()]

    def _ignored(self, process_name):
        raw = self.cfg.get("task_ignore_processes", [])
        if isinstance(raw, str):
            raw = re.split(r"[,，;；\s]+", raw)
        name = (process_name or "").lower()
        return any(str(x).strip().lower() == name for x in raw if str(x).strip())

    def _display_name(self, process_name, cwd):
        """应用识别中心保存的精确规则；优先匹配进程+目录，其次仅进程。"""
        name = (process_name or "").lower()
        norm_cwd = os.path.normcase(os.path.abspath(cwd)) if cwd else ""
        fallback = ""
        for rule in self.cfg.get("task_name_rules", []) or []:
            if not isinstance(rule, dict):
                continue
            if str(rule.get("process", "")).strip().lower() != name:
                continue
            label = str(rule.get("name", "")).strip()
            if not label:
                continue
            rule_cwd = str(rule.get("cwd", "")).strip()
            if rule_cwd:
                try:
                    if os.path.normcase(os.path.abspath(rule_cwd)) == norm_cwd:
                        return label
                except Exception:
                    pass
            else:
                fallback = label
        return fallback or process_name

    def _poll(self):
        watch = self._watch_keywords()
        cmdline_on = bool(self.cfg.get("match_cmdline"))
        debounce = max(0, int(self.cfg.get("task_detect_delay", 8) or 0))
        found = {}
        for p in psutil.process_iter(["pid", "name", "create_time"]):
            info = p.info
            low = (info["name"] or "").lower()
            if not low or low == "system idle process" or p.pid == os.getpid():
                continue
            if self._ignored(low):
                continue
            hit = next((kw for kw in watch if kw in low), None)
            if not hit and cmdline_on:
                try:
                    cl = " ".join(p.cmdline() or []).lower()
                except Exception:
                    cl = ""
                if cl:
                    hit = next((kw for kw in watch if len(kw) >= 5 and kw in cl), None)
            if not hit:
                continue
            try:
                cwd = p.cwd() or ""
            except Exception:
                cwd = ""
            # 桌宠/守护自己的进程（cwd 就是安装目录）不算任务
            if self.app_dir and cwd and \
                    os.path.normcase(os.path.abspath(cwd)) == self.app_dir:
                continue
            key = (low, cwd)
            g = found.setdefault(key, {"name": self._display_name(low, cwd),
                                       "raw_name": low, "cwd": cwd, "pids": [],
                                       "start": info["create_time"] or 0,
                                       "cpu_sum": 0.0, "cpu_n": 0, "cpu_peak": 0.0})
            g["pids"].append(p.pid)
            if info["create_time"] and info["create_time"] < g["start"]:
                g["start"] = info["create_time"]
        # CPU 采样：复用 Process 实例，第二轮起才会得到有效区间值。
        live_pids = set()
        for key, g in found.items():
            for pid in g["pids"]:
                live_pids.add(pid)
                sampled = False
                try:
                    proc = self._cpu_procs.get(pid)
                    if proc is None:
                        proc = psutil.Process(pid)
                        proc.cpu_percent(None)       # 预热本 PID
                        self._cpu_procs[pid] = proc
                        v = 0.0
                    else:
                        v = proc.cpu_percent(None)
                        sampled = True
                except Exception:
                    v = 0.0
                    self._cpu_procs.pop(pid, None)
                if sampled:
                    g["cpu_sum"] += v
                    g["cpu_n"] += 1
                    g["cpu_peak"] = max(g["cpu_peak"], v)
        for pid in list(self._cpu_procs):
            if pid not in live_pids:
                self._cpu_procs.pop(pid, None)
        # 新任务
        for key, g in found.items():
            if key not in self.groups:
                g["start_ts"] = time.time()
                g["ctx"] = {}
                self.groups[key] = g
            else:
                self.groups[key]["pids"] = g["pids"]
                self.groups[key]["name"] = self._display_name(g["raw_name"], g["cwd"])
                self.groups[key]["cpu_sum"] += g["cpu_sum"]
                self.groups[key]["cpu_n"] += g["cpu_n"]
                self.groups[key]["cpu_peak"] = max(self.groups[key]["cpu_peak"], g["cpu_peak"])
        # 任务结束
        for key in [k for k in self.groups if k not in found]:
            g = self.groups.pop(key)
            self._finalize(key, g)
        # 上下文 30 秒一刷；短暂子进程尚未通过防抖时不做昂贵采集。
        now = time.time()
        for key, g in self.groups.items():
            if now - g.get("start_ts", now) >= debounce and \
                    now - g.get("ctx_ts", 0) > 30:
                self._collect_ctx(key)
        self.tasks_changed.emit([
            {"key": k, "name": g["name"], "raw_name": g.get("raw_name", g["name"]),
             "cwd": g["cwd"], "pids": list(g.get("pids", [])),
             "seconds": now - g.get("start_ts", now)}
            for k, g in self.groups.items()
            if now - g.get("start_ts", now) >= debounce
        ])

    # ---------- 上下文 ----------
    def _collect_ctx(self, key):
        g = self.groups.get(key)
        if not g:
            return
        g["ctx_ts"] = time.time()
        ctx = {"branch": "", "dirty": 0, "files": []}
        cwd = g["cwd"]
        if cwd and os.path.isdir(cwd):
            try:
                r = subprocess.run(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
                                   capture_output=True, text=True, timeout=4,
                                   creationflags=CREATE_NO_WINDOW)
                if r.returncode == 0:
                    ctx["branch"] = r.stdout.strip()
                    r2 = subprocess.run(["git", "-C", cwd, "status", "--porcelain"],
                                        capture_output=True, text=True, timeout=4,
                                        creationflags=CREATE_NO_WINDOW)
                    ctx["dirty"] = len([l for l in r2.stdout.splitlines() if l.strip()])
            except Exception:
                pass
            ctx["files"] = self._recent_files(cwd)
        g["ctx"] = ctx
        self.context_ready.emit({"key": key, "name": g["name"], "ctx": ctx})

    @staticmethod
    def _recent_files(cwd, limit=5):
        skip = {".git", "node_modules", "__pycache__", ".idea", "venv", ".venv",
                "dist", "build", "target", ".gradle", "vendor"}
        cand = []
        try:
            for root, dirs, files in os.walk(cwd):
                rel = os.path.relpath(root, cwd)
                depth = 0 if rel == "." else rel.count(os.sep) + 1
                dirs[:] = [d for d in dirs if d not in skip][:60]
                if depth >= 2:
                    dirs[:] = []
                    continue
                for fn in files:
                    try:
                        fp = os.path.join(root, fn)
                        cand.append((os.path.getmtime(fp), fp))
                    except OSError:
                        pass
                if len(cand) > 400:
                    break
        except Exception:
            pass
        cand.sort(reverse=True)
        return [fp for _, fp in cand[:limit]]

    # ---------- 归档 ----------
    def _finalize(self, key, g):
        secs = time.time() - g.get("start_ts", time.time())
        # 用户在识别中心刚设为忽略的任务不应因消失而产生一条完成记录。
        if self._ignored(g.get("raw_name", g.get("name", ""))):
            return
        # 临时 shell、编译器子进程等不进入历史，也不触发完成通知。
        min_seconds = max(0, int(self.cfg.get("task_min_seconds", 15) or 0))
        if secs < min_seconds:
            return
        ctx = g.get("ctx", {})
        avg = g["cpu_sum"] / g["cpu_n"] if g.get("cpu_n") else 0.0
        failed, err = self._scan_failure()
        rec = {
            "end": time.strftime("%Y-%m-%d %H:%M:%S"),
            "end_ts": time.time(),
            "name": g["name"],
            "process": g.get("raw_name", g["name"]),
            "cwd": g.get("cwd", ""),
            "seconds": round(secs),
            "avg_cpu": round(avg, 1),
            "peak_cpu": round(g.get("cpu_peak", 0.0), 1),
            "branch": ctx.get("branch", ""),
            "files": ctx.get("files", []),
            "failed": failed,
            "error": err,
        }
        try:
            os.makedirs(os.path.dirname(self.history_path), exist_ok=True)
            with open(self.history_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        rec["count_today"] = self.count_today()
        self.task_done.emit(rec)

    def _scan_failure(self):
        path = self.cfg.get("task_log_path") or ""
        if not path or not os.path.isfile(path):
            return False, ""
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - 8000))
                text = f.read().decode("utf-8", "ignore").lower()
            m = re.findall(r"^.*(?:error|traceback|exception|failed).*$", text, re.M)
            if m:
                return True, m[-1].strip()[:200]
        except Exception:
            pass
        return False, ""

    def count_today(self):
        today = time.strftime("%Y-%m-%d")
        n = 0
        try:
            with open(self.history_path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        if json.loads(line).get("end", "").startswith(today):
                            n += 1
                    except Exception:
                        pass
        except OSError:
            pass
        return n
