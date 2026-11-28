# -*- coding: utf-8 -*-
"""Aris 桌宠 —— 主程序。

技术栈：PyQt5 + psutil + requests（+ ctypes 访问 Win32/WASAPI）。
启动：python main.py；自测：python main.py --selftest；布局预览：python main.py --grab。
"""
import argparse
import ctypes
import sys as _sys
print("[main.py] 启动，Python %s" % _sys.version.split()[0], flush=True)
import datetime
import html as html_mod
import json
import math
import os
import random
import re
import sys
import time
import traceback
import psutil
import requests

from qt_runtime import prepare_qt
prepare_qt()

from PyQt5.QtCore import (QEvent, QPoint, QRect, QRectF, QSize, Qt,
                          QPropertyAnimation, QTimer, QThread, pyqtSignal)
from PyQt5.QtGui import (QColor, QFont, QFontMetrics, QIcon, QPainter,
                         QPainterPath, QPen, QPixmap, QRadialGradient)
try:
    from PyQt5.QtSvg import QSvgRenderer
except ImportError:
    QSvgRenderer = None
from PyQt5.QtWidgets import (QAction, QActionGroup, QApplication, QButtonGroup, QCheckBox,
                             QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                             QInputDialog, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                             QMessageBox,
                             QPlainTextEdit, QProgressBar, QPushButton,
                             QScrollArea, QSpinBox, QStackedWidget,
                             QSystemTrayIcon, QTableWidget, QTableWidgetItem,
                             QTextBrowser, QTextEdit, QToolButton, QVBoxLayout,
                             QWidget)

import services
from pet_animation import SpriteAnimation
from pet_reactions import REACTIONS, ReactionController, scene_for
from music_watcher import (MusicWorker, VK_MEDIA_NEXT, VK_MEDIA_PLAY_PAUSE,
                           VK_MEDIA_PREV, bring_cloudmusic_front,
                           send_media_key)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ASSET_DIR = os.path.join(APP_DIR, "assets")
DATA_DIR = os.path.join(APP_DIR, "data")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LINES_PATH = os.path.join(APP_DIR, "lines.json")
PID_PATH = os.path.join(DATA_DIR, "pet.pid")
MUTEX_NAME = "ArisDeskPet_SingleInstance"     # 单实例互斥体（内核维护，随进程释放）
EXIT_FLAG = os.path.join(DATA_DIR, "normal_exit.flag")
ERROR_LOG = os.path.join(APP_DIR, "pet_error.log")
QT_LOG = os.path.join(APP_DIR, "qt_warnings.log")

FONT = "Microsoft YaHei UI"
PAL = {}


def _apply_palette(night):
    """日间 / 夜间两套界面配色；切换后调用全局刷新。"""
    if night:
        PAL.update({
            "night": True,
            "ink": QColor(232, 237, 248),
            "ink_soft": QColor(160, 172, 200),
            "card_bg": QColor(34, 40, 62, 228),
            "card_border": QColor(96, 116, 165, 130),
            "track": QColor(52, 60, 86),
            "btn_bg": QColor(46, 54, 78),
            "panel_bg": QColor(28, 33, 52, 244),
        })
    else:
        PAL.update({
            "night": False,
            "ink": QColor(47, 59, 85),
            "ink_soft": QColor(120, 132, 158),
            "card_bg": QColor(248, 250, 255, 232),
            "card_border": QColor(150, 175, 225, 120),
            "track": QColor(226, 233, 245),
            "btn_bg": QColor(233, 239, 250),
            "panel_bg": QColor(250, 251, 255, 246),
        })


_apply_palette(False)
ACCENT = QColor(79, 140, 255)
WARN = QColor(255, 92, 92)

# ---------------- 日志与兜底 ----------------

def _log(path, msg):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except OSError:
        pass


def _excepthook(tp, val, tb):
    _log(ERROR_LOG, "".join(traceback.format_exception(tp, val, tb)))


def _qt_handler(mode, ctx, msg):
    _log(QT_LOG, str(msg))


sys.excepthook = _excepthook

# ---------------- 配置与台词 ----------------

def load_config():
    cfg = {
        "watch_processes": [], "match_cmdline": True, "city": "",
        "pet_height": 280, "task_log_path": "", "quick_launch": [],
        "task_detect_delay": 8, "task_min_seconds": 15,
        "task_ignore_processes": [], "task_name_rules": [],
        "deepseek_token": "", "deepseek_api_key": "", "night_mode": False,
        "show_weather": True, "show_status": True, "show_task_card": True,
        "show_music_card": True, "enable_quick_panel": True,
        "allow_notify": True, "notify_on_task_done": True,
        "fullscreen_fade": True, "autostart": False, "quiet": False,
        "pet_state": "auto",
        "pos": None,
    }
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def load_lines():
    try:
        with open(LINES_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ---------------- Win32 小工具 ----------------
kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_ulong)]


def idle_seconds():
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    tick = kernel32.GetTickCount()
    return max(0.0, ((tick - lii.dwTime) & 0xFFFFFFFF) / 1000.0)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong),
                ("rcMonitor", _RECT), ("rcWork", _RECT),
                ("dwFlags", ctypes.c_ulong)]


_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "SysListView32"}


def foreground_fullscreen(extra_hwnds=()):
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd in extra_hwnds:
        return False
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    if buf.value in _SHELL_CLASSES:
        return False
    rc = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return False
    mon = user32.MonitorFromWindow(hwnd, 2)     # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    return (rc.left, rc.top, rc.right, rc.bottom) == \
           (mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom)


def pid_alive(pid):
    if not pid:
        return False
    h = kernel32.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFORMATION
    if not h:
        return False
    ec = ctypes.c_ulong()
    ok = kernel32.GetExitCodeProcess(h, ctypes.byref(ec))
    kernel32.CloseHandle(h)
    return bool(ok) and ec.value == 259        # STILL_ACTIVE


# ---------------- 屏幕 / DPI 适配 ----------------

def dpr_of(widget=None):
    """取设备像素比（高 DPI 下 >1）。"""
    try:
        if widget is not None:
            return max(1.0, float(widget.devicePixelRatioF()))
    except Exception:
        pass
    try:
        scr = QApplication.primaryScreen()
        if scr is not None:
            return max(1.0, float(scr.devicePixelRatio()))
    except Exception:
        pass
    return 1.0


def screen_for(widget):
    """窗口当前所属屏幕：优先窗口句柄，其次窗口中心点，最后主屏。"""
    try:
        wh = widget.windowHandle()
        if wh is not None and wh.screen() is not None:
            return wh.screen()
    except Exception:
        pass
    try:
        scr = QApplication.screenAt(widget.frameGeometry().center())
        if scr is not None:
            return scr
    except Exception:
        pass
    return QApplication.primaryScreen()


def avail_rect(widget=None):
    """可用工作区（自动排除任务栏）。widget 为空时用主屏。"""
    try:
        scr = screen_for(widget) if widget is not None else QApplication.primaryScreen()
        if scr is not None:
            return scr.availableGeometry()
    except Exception:
        pass
    return QRect(0, 0, 1920, 1080)


def fit_size(w, h, widget=None, h_ratio=0.88, min_h=180, min_w=200):
    """按所在屏幕收缩尺寸（仅在小于设计尺寸时生效），保证弹窗完整可见。"""
    av = avail_rect(widget)
    return (max(min_w, min(int(w), av.width() - 20)),
            max(min_h, min(int(h), int(av.height() * h_ratio))))


# ---------------- 绘制小工具 ----------------

def draw_weather_icon(p, kind, cx, cy, r):
    """在 painter 上以 (cx,cy) 为中心画天气小图标。"""
    p.setRenderHint(QPainter.Antialiasing, True)
    if kind == "sunny":
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 196, 80))
        p.drawEllipse(QPointF_(cx, cy), r * 0.5, r * 0.5)
        p.setPen(QPen(QColor(255, 178, 60), 2, Qt.SolidLine, Qt.RoundCap))
        for i in range(8):
            a = math.pi / 4 * i
            p.drawLine(QPointF_(cx + math.cos(a) * r * 0.66, cy + math.sin(a) * r * 0.66),
                       QPointF_(cx + math.cos(a) * r * 0.92, cy + math.sin(a) * r * 0.92))
    elif kind == "cloudy":
        _cloud(p, cx, cy, r, QColor(168, 182, 205))
    elif kind == "rain":
        _cloud(p, cx, cy - r * 0.12, r * 0.92, QColor(148, 163, 190))
        p.setPen(QPen(QColor(90, 150, 255), 2, Qt.SolidLine, Qt.RoundCap))
        for i in range(3):
            x = cx + (i - 1) * r * 0.38
            p.drawLine(QPointF_(x, cy + r * 0.32), QPointF_(x - r * 0.12, cy + r * 0.62))
    elif kind == "snow":
        _cloud(p, cx, cy - r * 0.12, r * 0.92, QColor(168, 182, 205))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(140, 190, 255))
        for i in range(3):
            p.drawEllipse(QPointF_(cx + (i - 1) * r * 0.4, cy + r * 0.45), r * 0.1, r * 0.1)
    elif kind == "thunder":
        _cloud(p, cx, cy - r * 0.14, r * 0.92, QColor(120, 130, 155))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 205, 64))
        path = QPainterPath()
        path.moveTo(cx + r * 0.05, cy + r * 0.1)
        path.lineTo(cx - r * 0.22, cy + r * 0.5)
        path.lineTo(cx - r * 0.02, cy + r * 0.5)
        path.lineTo(cx - r * 0.12, cy + r * 0.9)
        path.lineTo(cx + r * 0.25, cy + r * 0.36)
        path.lineTo(cx + r * 0.02, cy + r * 0.36)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "fog":
        p.setPen(QPen(QColor(168, 182, 205), r * 0.16, Qt.SolidLine, Qt.RoundCap))
        for i, w in enumerate((0.9, 0.65, 0.8)):
            y = cy + (i - 1) * r * 0.42
            p.drawLine(QPointF_(cx - r * w * 0.6, y), QPointF_(cx + r * w * 0.6, y))


def _cloud(p, cx, cy, r, color):
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF_(cx - r * 0.34, cy + r * 0.1), r * 0.34, r * 0.3)
    p.drawEllipse(QPointF_(cx + r * 0.3, cy + r * 0.08), r * 0.38, r * 0.32)
    p.drawEllipse(QPointF_(cx, cy - r * 0.18), r * 0.44, r * 0.4)
    p.drawRoundedRect(QRectF_(cx - r * 0.62, cy + r * 0.05, r * 1.24, r * 0.36), r * 0.18, r * 0.18)


def QPointF_(x, y):
    from PyQt5.QtCore import QPointF
    return QPointF(x, y)


def QRectF_(x, y=None, w=None, h=None):
    from PyQt5.QtCore import QRectF
    if y is None:
        return QRectF(x)
    return QRectF(x, y, w, h)


def paint_card_base(p, rect, radius=14):
    p.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF_(rect.x(), rect.y(), rect.width(), rect.height()), radius, radius)
    p.fillPath(path, PAL["card_bg"])
    p.setPen(QPen(PAL["card_border"], 1))
    p.drawPath(path)


def elide(fm, text, w):
    return fm.elidedText(text, Qt.ElideRight, w)


_sprite_cache = {}
SPRITE_FILES = {
    "idle": "idle.png",
    "work": "work.png",
    "rest": "rest.png",
    "sleepy": "sleepy.png",
    "celebrate": "celebrate.png",
    "error": "error.png",
    "music": "music.png",
}


def scaled_sprite(state, max_h, max_w, dpr=1.0):
    """按逻辑尺寸缩放立绘；内部按物理像素加载以适配高 DPI 屏幕。"""
    dpr = max(1.0, float(dpr))
    key = (state, max_h, max_w, round(dpr, 2))
    if key in _sprite_cache:
        return _sprite_cache[key]
    path = os.path.join(ASSET_DIR, SPRITE_FILES.get(state, "idle.png"))
    # 新状态资源缺失时安全回退，便于代码与美术资源分开更新。
    if not os.path.isfile(path):
        path = os.path.join(ASSET_DIR, "work.png" if state == "work" else "idle.png")
    src = QPixmap(path)
    ph = max(1, int(round(max_h * dpr)))
    pw = max(0, int(round((max_w or 0) * dpr)))
    if max_w:
        pm = src.scaled(pw, ph, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    else:
        pm = src.scaledToHeight(ph, Qt.SmoothTransformation)
    pm.setDevicePixelRatio(dpr)
    if len(_sprite_cache) > 32:
        _sprite_cache.clear()
    _sprite_cache[key] = pm
    return pm


def tray_pixmap():
    pm = scaled_sprite("idle", 64, 64, dpr_of())
    if pm.height() > 64:
        pm = pm.scaledToHeight(64, Qt.SmoothTransformation)
    return pm


# ---------------- 台词气泡 ----------------
class BubbleWidget(QWidget):
    BUBBLE_H = 66

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.tail_x = 120
        self._text = ""
        self._font = QFont(FONT, 11)
        self._font.setWeight(QFont.DemiBold)

    def say(self, text, tail_x):
        self._text = text
        self.tail_x = tail_x
        self.update()

    def paintEvent(self, _ev):
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        body = QRectF_(6, 2, w - 12, h - 16)
        path = QPainterPath()
        path.addRoundedRect(body, 14, 14)
        tx = min(max(self.tail_x, body.x() + 26), body.x() + body.width() - 26)
        tail = QPainterPath()
        tail.moveTo(tx - 9, body.y() + body.height() - 0.5)
        tail.lineTo(tx + 9, body.y() + body.height() - 0.5)
        tail.lineTo(tx, body.y() + body.height() + 12)
        tail.closeSubpath()
        joined = path.united(tail)
        p.fillPath(joined, PAL["card_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(joined)
        # 文本：最多两行，超出省略
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        maxw = w - 52
        lines = []
        cur = ""
        for ch in self._text:
            if cur and fm.horizontalAdvance(cur + ch) > maxw:
                lines.append(cur)
                cur = ch
                if len(lines) == 2:
                    break
            else:
                cur += ch
        if len(lines) < 2 and cur:
            lines.append(cur)
        if len(lines) == 2:
            second = lines[1] + ("…" if "".join(lines) != self._text else "")
            lines[1] = elide(fm, second, maxw)
        ty = 2 + (h - 20 - len(lines) * fm.height()) / 2
        p.setPen(QPen(PAL["ink"]))
        for line in lines:
            p.drawText(QPointF_(24, ty + fm.ascent()), line)
            ty += fm.height()


# ---------------- 角色画布 ----------------
class PetCanvas(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.state = "idle"
        self._fade_start = 0.0
        self._fade_duration = 0.55
        self._old_state = None
        self.animation = SpriteAnimation(os.path.join(ASSET_DIR, "animations"))
        for error in self.animation.errors:
            _log(ERROR_LOG, "动画资源回退: " + error)
        self._animation_start = time.monotonic()
        self._old_animation_start = self._animation_start
        self._animation_timer = QTimer(self)
        self._animation_timer.setInterval(33)
        self._animation_timer.timeout.connect(self._tick_animation)
        self._press_pos = None
        self._dragging = False
        self._stars = [(random.uniform(0.06, 0.94), random.uniform(0.08, 0.45),
                        random.uniform(0.9, 2.0), random.uniform(0, 6.3))
                       for _ in range(16)]
        self.setMouseTracking(False)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._animation_timer.start()

    def hideEvent(self, ev):
        self._animation_timer.stop()
        super().hideEvent(ev)

    def _tick_animation(self):
        if self.isVisible() and self.window.windowOpacity() > 0.01:
            self.update()

    def _sprite(self, state, started, h, w, dpr):
        pm = self.animation.pixmap(state, time.monotonic() - started, h, w, dpr)
        return pm if pm is not None else scaled_sprite(state, h, w, dpr)

    def set_state(self, state, restart=False):
        if state == self.state and not restart:
            return
        self._old_state = self.state
        self._fade_duration = 0.28 if '_' in state or '_' in self.state else 0.55
        self._old_animation_start = self._animation_start
        if restart or self.animation.resolve(state) != self.animation.resolve(self.state):
            self._animation_start = time.monotonic()
        self.state = state
        self._fade_start = time.monotonic()
        self._tick_fade()

    def _tick_fade(self):
        if self._old_state is None:
            return
        if time.monotonic() - self._fade_start < self._fade_duration:
            self.update()
            QTimer.singleShot(33, self._tick_fade)
        else:
            self._old_state = None
            self.update()

    # 拖拽 / 点击 全部转发给主窗口处理
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._press_pos = ev.globalPos()
            self._dragging = False
            self.window.drag_begin(ev.globalPos())

    def mouseMoveEvent(self, ev):
        if self._press_pos is not None and (ev.globalPos() - self._press_pos).manhattanLength() > 6:
            self._dragging = True
            self.window.drag_move(ev.globalPos())

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            dragging, self._dragging, self._press_pos = self._dragging, False, None
            self.window.drag_end(dragging)

    def mouseDoubleClickEvent(self, ev):
        self.window.on_pet_double_click()

    def contextMenuEvent(self, ev):
        self.window.toggle_ds_bar()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        dpr = dpr_of(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        pm = self._sprite(self.state, self._animation_start, h, w - 8, dpr)
        old = None
        t = 1.0
        if self._old_state:
            t = (time.monotonic() - self._fade_start) / self._fade_duration
            if t >= 1.0:
                self._old_state = None
            else:
                old = self._sprite(self._old_state, self._old_animation_start, h, w - 8, dpr)
        # 角色背后的多层氛围光晕：工作暖橙 / 空闲冷蓝
        work = scene_for(self.state) == "work" or (self._old_state and t < 0.5 and scene_for(self._old_state) == "work")
        base = QColor(255, 170, 92) if work else QColor(122, 168, 255)
        cx, cy = w / 2, h * 0.5
        pulse = 5 * math.sin(time.time() * 1.7)
        for i, (rx, ry, a) in enumerate([(0.62, 0.5, 30), (0.48, 0.38, 24), (0.34, 0.27, 18)]):
            grad = QRadialGradient(cx, cy, max(rx * w, ry * h))
            c = QColor(base)
            c.setAlpha(min(255, int((a + pulse) * (0.7 if PAL["night"] else 1.0))))
            grad.setColorAt(0, c)
            c2 = QColor(base)
            c2.setAlpha(0)
            grad.setColorAt(1, c2)
            p.setBrush(grad)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF_(cx, cy), rx * w, ry * h)
        if PAL["night"]:
            # 夜间模式：立绘周围点缀闪烁的星星
            tt = time.time()
            p.setPen(Qt.NoPen)
            for sx, sy, sr, ph in self._stars:
                tw = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(tt * 1.8 + ph))
                sc = QColor(255, 244, 214)
                sc.setAlpha(int(210 * tw))
                p.setBrush(sc)
                p.drawEllipse(QPointF_(sx * w, sy * h), sr, sr)
        # 立绘（底部对齐居中），切换时交叉淡化（按逻辑尺寸定位）
        pw, ph = pm.width() / dpr, pm.height() / dpr
        x = (w - pw) / 2
        y = h - ph
        if old is not None and t < 1.0:
            p.setOpacity(1.0 - max(0.0, min(1.0, t)))
            ow, oh = old.width() / dpr, old.height() / dpr
            p.drawPixmap(int((w - ow) / 2), int(h - oh), old)
            p.setOpacity(max(0.0, min(1.0, t)))
        p.drawPixmap(int(x), int(y), pm)
        self.animation.paint_effects(p, self.state, time.monotonic() - self._animation_start,
                                     QRectF(x, y, pw, ph))
        p.setOpacity(1.0)


# ---------------- 底部状态栏 ----------------
class StatusStrip(QWidget):
    H = 30

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.d = {}

    def set_stats(self, d):
        self.d = d or {}
        self.update()

    def has_data(self):
        return bool(self.d)

    @staticmethod
    def _fmt_speed(kb):
        if kb >= 1024:
            return f"{kb / 1024:.1f}M"
        if kb >= 10:
            return f"{kb:.0f}K"
        return f"{kb:.1f}K"

    # 各指标专属颜色，便于区分；占用超 80% 时统一变红告警
    NET_UP = QColor(53, 196, 111)
    NET_DOWN = QColor(255, 159, 67)
    MEM_COLOR = QColor(155, 109, 255)

    def paintEvent(self, _ev):
        p = QPainter(self)
        paint_card_base(p, QRectF_(4, 0, self.width() - 8, self.height() - 6), 12)
        w, h = self.width(), self.height()
        d = self.d
        f8 = QFont(FONT, 8)
        fm8 = QFontMetrics(f8)
        cf = QFont(FONT, 9)
        cf.setBold(True)
        fmc = QFontMetrics(cf)
        bar_w, bar_h = 84, 8
        by = (h - 6 - bar_h) / 2
        y8 = (h - 6 - fm8.height()) / 2 + fm8.ascent()
        y9 = (h - 6 - fmc.height()) / 2 + fmc.ascent()
        margin = 20

        def draw_bar(x, val, color):
            p.setPen(Qt.NoPen)
            p.setBrush(PAL["track"])
            p.drawRoundedRect(QRectF_(x, by, bar_w, bar_h), 4, 4)
            p.setBrush(WARN if val > 80 else color)
            p.drawRoundedRect(QRectF_(x, by, max(6.0, bar_w * val / 100.0), bar_h), 4, 4)

        if not d:
            # 尚未采集到数据：明确提示，而不是显示成 0%
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QRectF_(0, 0, w, h - 6), Qt.AlignCenter,
                       "正在读取系统状态…（若长时间无数据请查看 pet_error.log）")
            return
        up_t = f"↑{self._fmt_speed(d.get('net_sent', 0))}"
        dn_t = f"↓{self._fmt_speed(d.get('net_recv', 0))}"
        now = time.strftime("%H:%M")
        pct_w = fm8.horizontalAdvance("100%")
        w_cpu = fm8.horizontalAdvance("CPU") + 6 + bar_w + 6 + pct_w
        w_mem = fm8.horizontalAdvance("内存") + 6 + bar_w + 6 + pct_w
        w_net = fm8.horizontalAdvance(up_t) + 4 + fm8.horizontalAdvance(dn_t)
        w_clk = fmc.horizontalAdvance(now)
        gap = max(14.0, (w - 2 * margin - (w_cpu + w_mem + w_net + w_clk)) / 3.0)
        x = float(margin)
        # CPU（蓝）
        p.setFont(f8)
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(x, y8), "CPU")
        x += fm8.horizontalAdvance("CPU") + 6
        draw_bar(x, d.get("cpu", 0), ACCENT)
        x += bar_w + 6
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(x, y8), f"{d.get('cpu', 0):.0f}%")
        x += pct_w + gap
        # 内存（紫）
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(x, y8), "内存")
        x += fm8.horizontalAdvance("内存") + 6
        draw_bar(x, d.get("mem", 0), self.MEM_COLOR)
        x += bar_w + 6
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(x, y8), f"{d.get('mem', 0):.0f}%")
        x += pct_w + gap
        # 网速：上行绿 / 下行橙
        p.setPen(QPen(self.NET_UP))
        p.drawText(QPointF_(x, y8), up_t)
        x += fm8.horizontalAdvance(up_t) + 4
        p.setPen(QPen(self.NET_DOWN))
        p.drawText(QPointF_(x, y8), dn_t)
        x += fm8.horizontalAdvance(dn_t) + gap
        # 时间
        p.setFont(cf)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(x, y9), now)


# ---------------- 右侧卡片 ----------------
class WeatherCard(QWidget):
    """天气卡：右上角小按钮切换「当前天气 / 三天预报」内嵌视图。

    三天视图超出卡片高度的部分可通过滚轮/拖动滚动条查看；
    进入三天视图 30 秒后自动切回当前天气（手动切回则取消计时）。
    """
    H = 80
    ROW_H = 34

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.data = None
        self.mode = "now"          # now / detail
        self.scroll_y = 0
        self._chip = QRect()
        self._dragging = False
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(lambda: self.set_mode("now"))
        self.setToolTip("点右上角「三天」查看预报，30 秒后自动返回")

    def set_data(self, d):
        self.data = d
        self.update()

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        self.scroll_y = 0
        if mode == "detail":
            self._auto_timer.start(30000)
        else:
            self._auto_timer.stop()
        self.update()

    def _header_h(self):
        return 26

    def _content_rect(self):
        return QRect(0, self._header_h() + 2, self.width() - 10, self.height() - self._header_h() - 10)

    def _max_scroll(self):
        if not (self.data and self.data.get("daily")):
            return 0
        total = len(self.data["daily"]) * self.ROW_H
        return max(0, total - self._content_rect().height() + 4)

    def _chip_rect(self):
        label = "返回" if self.mode == "detail" else "三天"
        w = 10 + QFontMetrics(QFont(FONT, 7)).horizontalAdvance(label)
        return QRect(self.width() - w - 8, 6, w, 16)

    def mousePressEvent(self, ev):
        pos = ev.pos()
        if self._chip_rect().contains(pos):
            self.set_mode("detail" if self.mode == "now" else "now")
            return
        if self.mode == "detail":
            self._dragging = True
            self._drag_y = ev.globalPos().y()
        elif self.data:
            self.set_mode("detail")

    def mouseMoveEvent(self, ev):
        if self._dragging:
            self.scroll_y = max(0, min(self._max_scroll(),
                                       self.scroll_y - (ev.globalPos().y() - self._drag_y)))
            self._drag_y = ev.globalPos().y()
            self.update()

    def mouseReleaseEvent(self, _ev):
        self._dragging = False

    def wheelEvent(self, ev):
        if self.mode == "detail":
            self.scroll_y = max(0, min(self._max_scroll(),
                                       self.scroll_y - ev.angleDelta().y() // 120 * 22))
            self.update()

    def _weekday(self, date_str):
        try:
            return ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][
                time.strptime(date_str, "%Y-%m-%d").tm_wday]
        except Exception:
            return ""

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        paint_card_base(p, QRectF_(0, 0, self.width(), self.height()))
        w, h = self.width(), self.height()
        d = self.data
        # 头部：城市 + 右上角切换小按钮
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(14, 18), "天气 · " + (d["city"] if d else "--"))
        chip = self._chip_rect()
        self._chip = chip
        chip_bg = QColor(52, 60, 86) if PAL["night"] else QColor(233, 239, 250)
        p.setPen(Qt.NoPen)
        p.setBrush(chip_bg)
        p.drawRoundedRect(QRectF_(chip), 8, 8)
        p.setPen(QPen(PAL["ink"]))
        p.setFont(QFont(FONT, 7))
        p.drawText(QRectF_(chip), Qt.AlignCenter, "返回" if self.mode == "detail" else "三天")

        if not d:
            p.setPen(QPen(PAL["ink"]))
            p.setFont(QFont(FONT, 10))
            p.drawText(QPointF_(14, 50), "天气获取中…")
            return

        if self.mode == "now":
            draw_weather_icon(p, d["kind"], 34, 48, 16)
            p.setPen(QPen(PAL["ink"]))
            f = QFont(FONT, 15)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QPointF_(58, 52), f"{d['temp']}℃")
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(118, 52), d["desc"])
            return

        # 三天预报视图（带滚动）
        crect = self._content_rect()
        p.setClipRect(QRectF_(crect))
        y = crect.top() + 4 - self.scroll_y
        p.setFont(QFont(FONT, 8))
        fm = QFontMetrics(p.font())
        for day in d.get("daily", []):
            if y + self.ROW_H >= crect.top() and y <= crect.bottom():
                draw_weather_icon(p, day["kind"], 20, y + self.ROW_H / 2, 8)
                p.setPen(QPen(PAL["ink"]))
                p.setFont(QFont(FONT, 8))
                p.drawText(QPointF_(36, y + 14), day["date"][5:] + " " + self._weekday(day["date"]))
                p.setPen(QPen(PAL["ink_soft"]))
                p.drawText(QPointF_(36, y + 27), day["desc"])
                p.setPen(QPen(PAL["ink"]))
                tf = QFont(FONT, 8)
                tf.setBold(True)
                p.setFont(tf)
                p.drawText(QPointF_(w - 52, y + 20), f"{day['min']}~{day['max']}℃")
            y += self.ROW_H
        p.setClipping(False)
        # 滚动条
        mx = self._max_scroll()
        if mx > 0:
            track_h = crect.height()
            thumb_h = max(16, int(track_h * track_h / (track_h + mx)))
            thumb_y = crect.top() + (track_h - thumb_h) * self.scroll_y // max(1, mx)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(120, 132, 158, 60))
            p.drawRoundedRect(QRectF_(w - 7, crect.top(), 4, track_h), 2, 2)
            p.setBrush(PAL["ink_soft"])
            p.drawRoundedRect(QRectF_(w - 7, thumb_y, 4, thumb_h), 2, 2)


class MusicCard(QWidget):
    """音乐卡：封面 + 曲目信息 + 进度条 + 播放控制。"""
    H = 136

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.title = ""
        self.artist = ""
        self.playing = False
        self.elapsed_ms = 0
        self.duration_ms = 0
        self.cover = None
        self._btns = {}

    def set_track(self, artist, song):
        self.artist, self.title = artist, song
        self.update()

    def set_state(self, playing):
        self.playing = playing
        self.update()

    def set_progress(self, ms, dur):
        self.elapsed_ms, self.duration_ms = ms, dur
        self.update()

    def set_cover(self, path):
        self.cover = QPixmap(path) if path and os.path.isfile(path) else None
        self.update()

    def _button_rects(self):
        s, gap = 20, 8
        total = 3 * s + 2 * gap
        x = (self.width() - total) // 2
        y = self.height() - 28
        return {"prev": QRect(x, y, s, s),
                "play": QRect(x + s + gap, y, s, s),
                "next": QRect(x + 2 * (s + gap), y, s, s)}

    def mousePressEvent(self, ev):
        pos = ev.pos()
        for name, rect in self._button_rects().items():
            if rect.contains(pos):
                vk = {"prev": VK_MEDIA_PREV, "play": VK_MEDIA_PLAY_PAUSE,
                      "next": VK_MEDIA_NEXT}[name]
                send_media_key(vk)
                return
        self.window.music_blank_click()

    def mouseReleaseEvent(self, _ev):
        pass

    def wheelEvent(self, ev):
        pass

    def contextMenuEvent(self, ev):
        m = QMenu(self)
        m.addAction("打开网易云音乐", self.window.music_open_client)
        m.addAction("播放 / 暂停", lambda: send_media_key(VK_MEDIA_PLAY_PAUSE))
        m.addAction("隐藏音乐卡", lambda: self.window.set_card_visible("show_music_card", False))
        m.exec_(ev.globalPos())

    def paintEvent(self, _ev):
        p = QPainter(self)
        paint_card_base(p, QRectF_(0, 0, self.width(), self.height()))
        w, h = self.width(), self.height()
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(14, 16), "正在播放")
        # 封面
        cw = 54
        crect = QRectF_(14, 28, cw, cw)
        p.setRenderHint(QPainter.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(crect, 8, 8)
        p.save()
        p.setClipPath(clip)
        if self.cover and not self.cover.isNull():
            p.drawPixmap(crect.toRect(), self.cover)
        else:
            p.fillRect(crect, QColor(226, 233, 245) if not PAL["night"] else QColor(46, 54, 78))
            p.setPen(QPen(PAL["ink_soft"]))
            p.setFont(QFont(FONT, 20))
            p.drawText(crect.toRect(), Qt.AlignCenter, "♪")
        p.restore()
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(clip)
        # 曲目信息
        tx = 14 + cw + 10
        tw = w - tx - 14
        p.setPen(QPen(PAL["ink"]))
        f = QFont(FONT, 10)
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetrics(f)
        p.drawText(QPointF_(tx, 46), elide(fm, self.title or "未在播放", tw))
        p.setFont(QFont(FONT, 8))
        fm2 = QFontMetrics(p.font())
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(tx, 64), elide(fm2, self.artist, tw))
        # 进度条：整卡宽度，与按钮行分离
        bx, by, bw = 14, h - 42, w - 28
        p.setPen(Qt.NoPen)
        p.setBrush(PAL["track"])
        p.drawRoundedRect(QRectF_(bx, by, bw, 4), 2, 2)
        if self.duration_ms > 0:
            frac = min(1.0, self.elapsed_ms / max(1, self.duration_ms))
        else:
            frac = 0.35 + 0.25 * math.sin(time.time() * 2)
        p.setBrush(ACCENT)
        p.drawRoundedRect(QRectF_(bx, by, max(6.0, bw * frac), 4), 2, 2)
        # 按钮：上一首 / 播放暂停 / 下一首
        for name, r in self._button_rects().items():
            self._btns[name] = r
            cx, cy = r.center().x(), r.center().y()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(51, 80, 122) if not PAL["night"] else QColor(190, 205, 235))
            if name == "play":
                if self.playing:
                    p.drawRoundedRect(QRectF_(cx - 4.5, cy - 5, 3, 10), 1, 1)
                    p.drawRoundedRect(QRectF_(cx + 1.5, cy - 5, 3, 10), 1, 1)
                else:
                    path = QPainterPath()
                    path.moveTo(cx - 2.5, cy - 5.5)
                    path.lineTo(cx + 5.5, cy)
                    path.lineTo(cx - 2.5, cy + 5.5)
                    path.closeSubpath()
                    p.drawPath(path)
            elif name == "prev":
                p.drawRoundedRect(QRectF_(cx - 5, cy - 5, 2, 10), 1, 1)
                path = QPainterPath()
                path.moveTo(cx + 5, cy - 5)
                path.lineTo(cx + 5, cy + 5)
                path.lineTo(cx - 3, cy)
                path.closeSubpath()
                p.drawPath(path)
            else:
                p.drawRoundedRect(QRectF_(cx + 3, cy - 5, 2, 10), 1, 1)
                path = QPainterPath()
                path.moveTo(cx - 5, cy - 5)
                path.lineTo(cx - 5, cy + 5)
                path.lineTo(cx + 3, cy)
                path.closeSubpath()
                p.drawPath(path)


class TaskCard(QWidget):
    H = 68

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.name = ""
        self.mins = 0
        self.count = 0

    def set_task(self, name, mins, count):
        self.name, self.mins, self.count = name, mins, count
        self.update()

    def mousePressEvent(self, ev):
        self.window.show_task_detail()

    def paintEvent(self, _ev):
        p = QPainter(self)
        paint_card_base(p, QRectF_(0, 0, self.width(), self.height()))
        w = self.width()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(53, 196, 111) if self.name else QColor(190, 198, 214))
        p.drawEllipse(QPointF_(20, 20), 4, 4)
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(30, 24), "任务" if self.name else "任务 · 空闲")
        p.setPen(QPen(PAL["ink"]))
        f = QFont(FONT, 10)
        f.setBold(True)
        p.setFont(f)
        fm = QFontMetrics(f)
        p.drawText(QPointF_(14, 44), elide(fm, self.name or "没有在跑的任务", w - 28))
        if self.name:
            p.setFont(QFont(FONT, 8))
            p.setPen(QPen(PAL["ink_soft"]))
            fm2 = QFontMetrics(p.font())
            p.drawText(QPointF_(14, 60), fm2.elidedText(
                f"已用 {self.mins} 分 · 今日第 {self.count} 次", Qt.ElideRight, w - 28))


# ---------------- DeepSeek 用量 ----------------
DS_BLUE = QColor("#4D6BFE")


def draw_ds_whale(p, rect, color=QColor(255, 255, 255)):
    """简化的 DeepSeek 蓝鲸图标，画进 rect（QRect）。"""
    sc = min(rect.width() / 24.0, rect.height() / 24.0)
    p.save()
    p.translate(rect.x() + (rect.width() - 24 * sc) / 2,
                rect.y() + (rect.height() - 24 * sc) / 2)
    p.scale(sc, sc)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    body = QPainterPath()
    body.moveTo(2.2, 14.2)
    body.cubicTo(2.2, 8.2, 7.0, 4.6, 12.4, 5.1)
    body.cubicTo(15.8, 5.4, 18.2, 4.4, 20.4, 2.2)
    body.cubicTo(20.0, 4.6, 20.6, 6.4, 22.2, 7.6)
    body.cubicTo(20.6, 7.9, 19.4, 8.9, 18.8, 10.5)
    body.cubicTo(17.2, 14.4, 13.2, 17.0, 9.0, 16.8)
    body.cubicTo(6.2, 16.7, 3.8, 15.8, 2.2, 14.2)
    body.closeSubpath()
    p.drawPath(body)
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(QPointF_(7.4, 9.4), 1.15, 1.15)
    p.restore()


class DeepSeekWorker(QThread):
    """每小时拉取 DeepSeek 平台余额 / 今日消费 / tokens。"""
    ds_updated = pyqtSignal(dict)

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self._stop = False
        self._wake = False

    def wake(self):
        self._wake = True

    def stop(self):
        self._stop = True

    def _pause(self, sec):
        end = time.time() + sec
        while not self._stop and time.time() < end:
            if self._wake:
                break
            time.sleep(min(1.0, max(0.01, end - time.time())))
        self._wake = False

    @staticmethod
    def _sum_numbers(obj, skip=("time", "start", "end", "bucket")):
        if isinstance(obj, bool):
            return 0.0
        if isinstance(obj, str):
            try:
                return float(obj)
            except ValueError:
                return 0.0
        if isinstance(obj, (int, float)):
            return float(obj)
        if isinstance(obj, dict):
            return sum(DeepSeekWorker._sum_numbers(v, skip)
                       for k, v in obj.items() if k not in skip)
        if isinstance(obj, (list, tuple)):
            return sum(DeepSeekWorker._sum_numbers(v, skip) for v in obj)
        return 0.0

    def _get(self, sess, path, **params):
        r = sess.get("https://platform.deepseek.com" + path,
                     params=params or None, timeout=12)
        r.raise_for_status()
        j = r.json()
        if isinstance(j, dict) and j.get("code") not in (0, None):
            raise RuntimeError(str(j.get("message") or "接口返回异常"))
        return (j or {}).get("data", {}).get("biz_data") or {}

    def _fetch_once(self):
        api_key = (self.cfg.get("deepseek_api_key") or "").strip()
        web_token = (self.cfg.get("deepseek_token") or "").strip().strip('"')
        if web_token.startswith("{") and '"value"' in web_token:
            try:
                web_token = str(json.loads(web_token).get("value") or "").strip()
            except ValueError:
                pass
        if not api_key and not web_token:
            return {"ok": False, "error": "no_token"}
        out = {"ok": False, "error": "", "wallets": [], "updated": time.time()}
        cur_total = None
        cur = "CNY"
        # ---- 1) 官方 API：余额（稳定） ----
        if api_key:
            try:
                r = requests.get("https://api.deepseek.com/user/balance",
                                 headers={"Authorization": "Bearer " + api_key,
                                          "User-Agent": "Mozilla/5.0"}, timeout=12)
                j = r.json()
                if r.status_code != 200:
                    raise RuntimeError(str(j.get("error", {}).get("message") or
                                          ("HTTP %d" % r.status_code)))
                infos = j.get("balance_infos") or []
                infos.sort(key=lambda w: w.get("currency") != "CNY")
                if infos:
                    b0 = infos[0]
                    cur = b0.get("currency") or "CNY"
                    cur_total = float(b0.get("total_balance") or 0)
                    out["wallets"] = [{"balance": cur_total, "currency": cur, "bonus": False}]
                    out["topup"] = float(b0.get("topped_up_balance") or 0)
                    out["granted"] = float(b0.get("granted_balance") or 0)
                    out["is_available"] = bool(j.get("is_available"))
                out["ok"] = True
            except Exception as e:
                out["api_error"] = str(e)[:160]
        # ---- 2) 网页令牌：消费明细 / tokens（可能过期，失败不影响余额） ----
        if web_token:
            try:
                sess = requests.Session()
                sess.headers.update({"Authorization": "Bearer " + web_token,
                                     "User-Agent": "Mozilla/5.0",
                                     "Referer": "https://platform.deepseek.com/"})
                now = int(time.time())
                tz = int(-(time.daylight and time.altzone or time.timezone))
                day_start = now - (now + tz) % 86400
                t0 = datetime.datetime.fromtimestamp(now)
                month_start = int(datetime.datetime(t0.year, t0.month, 1).timestamp())
                month_end = int(datetime.datetime(t0.year + (t0.month == 12),
                                                  t0.month % 12 + 1, 1).timestamp())
                q_day = {"start": str(day_start), "end": str(day_start + 86400),
                         "tz": str(tz), "bucket": "day"}
                q_mon = {"start": str(month_start), "end": str(month_end),
                         "tz": str(tz), "bucket": "day"}
                summary = self._get(sess, "/api/v0/users/get_user_summary")
                cost = self._get(sess, "/api/v0/usage/by_api_key/cost", **q_day)
                try:
                    amount = self._get(sess, "/api/v0/usage/by_api_key/amount", **q_day)
                except Exception:
                    amount = {}
                try:
                    amount_mon = self._get(sess, "/api/v0/usage/by_api_key/amount", **q_mon)
                except Exception:
                    amount_mon = {}
                if not out["wallets"]:
                    bonus = summary.get("bonus_wallets") or []
                    ws = (summary.get("normal_wallets") or []) + bonus
                    ws.sort(key=lambda w: w.get("currency") != "CNY")
                    if ws:
                        cur = ws[0].get("currency") or "CNY"
                        cur_total = sum(float(w.get("balance") or 0) for w in ws
                                        if w.get("currency") == cur)
                        out["wallets"] = [{"balance": float(w.get("balance") or 0),
                                           "currency": w.get("currency") or "CNY",
                                           "bonus": w in bonus} for w in ws]
                    out["ok"] = True
                groups = [{"currency": (g.get("currency") or "CNY"),
                           "amount": self._sum_numbers(g.get("series"))}
                          for g in (cost.get("data") or [])]
                out["today_cost"] = sum(g["amount"] for g in groups)
                out["today_cost_currency"] = groups[0]["currency"] if groups else cur
                out["today_tokens"] = int(self._sum_numbers(amount.get("series")))
                out["month_tokens"] = int(self._sum_numbers(amount_mon.get("series")))
                tc = (summary.get("total_costs") or [{}])[0]
                out["total_cost"] = float(tc.get("amount") or 0)
            except Exception as e:
                msg = str(e)[:160]
                out["token_expired"] = "40003" in msg or "invalid" in msg.lower() or                                        "authorization" in msg.lower()
                if not out["token_expired"]:
                    out["token_error"] = msg
        # ---- 3) 无网页令牌时：今日消费按每小时余额差值估算 ----
        if cur_total is None and api_key and out.get("api_error"):
            pass
        if cur_total is not None:
            state_path = os.path.join(DATA_DIR, "deepseek_state.json")
            state = {}
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    state = json.load(f)
            except Exception:
                state = {}
            today = time.strftime("%Y-%m-%d")
            if state.get("date") != today or "last_total" not in state:
                state = {"date": today, "last_total": cur_total,
                         "today_spent": state.get("today_spent", 0.0)
                         if state.get("date") == today else 0.0}
            else:
                drop = state.get("last_total", cur_total) - cur_total
                if drop > 0.0000001:
                    state["today_spent"] = round(
                        state.get("today_spent", 0.0) + drop, 6)
            state["last_total"] = cur_total
            state["last_ts"] = time.time()
            try:
                with open(state_path, "w", encoding="utf-8") as f:
                    json.dump(state, f, ensure_ascii=False)
            except OSError:
                pass
            out["delta_today_cost"] = state.get("today_spent", 0.0)
        return out

    def run(self):
        while not self._stop:
            try:
                self.ds_updated.emit(self._fetch_once())
            except Exception as e:
                self.ds_updated.emit({"ok": False,
                                      "error": (str(e) or e.__class__.__name__)[:160]})
            self._pause(3600)


ASK_SYSTEM_PROMPT = (
    "你是爱丽丝，一个热爱游戏的机器人女孩，现在是老师桌面上的桌宠。"
    "说话规则：自称'爱丽丝'，称呼用户为'老师'；"
    "适当使用游戏术语（HP、MP、经验值、支线任务、讨伐、存档、buff）；"
    "语气天真烂漫、认真、元气。日常闲聊回答保持简短可爱（120字以内），"
    "技术或知识类问题可以详细，但依然保持爱丽丝的语气。用中文回答。"
)


class AskRequestThread(QThread):
    """一次性的 DeepSeek chat 请求线程。"""
    reply_ready = pyqtSignal(str, bool)      # (文本, 是否成功)

    def __init__(self, api_key, messages):
        super().__init__()
        self.api_key = api_key
        self.messages = messages

    def run(self):
        try:
            r = requests.post(
                "https://api.deepseek.com/chat/completions",
                headers={"Authorization": "Bearer " + self.api_key,
                         "User-Agent": "Mozilla/5.0",
                         "Content-Type": "application/json"},
                json={"model": "deepseek-chat", "messages": self.messages,
                      "temperature": 0.8, "max_tokens": 700},
                timeout=90)
            j = r.json()
            if r.status_code != 200:
                raise RuntimeError(str((j.get("error") or {}).get("message")
                                       or ("HTTP %d" % r.status_code)))
            text = ((j.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            self.reply_ready.emit(text or "（爱丽丝走神了，什么都没说…再问一次？）", True)
        except Exception as e:
            self.reply_ready.emit((str(e) or e.__class__.__name__)[:200], False)


class CleanWorker(QThread):
    """内存整理：只修剪用户应用的工作集（绝不结束进程）。

    防误杀过滤：仅当前用户的有窗口应用；跳过系统服务、桌宠/守护自身、
    前台进程、高 CPU 活跃进程、资源管理器。
    """
    clean_done = pyqtSignal(dict)

    def __init__(self, skip_cwd):
        super().__init__()
        self.skip_cwd = os.path.normcase(os.path.abspath(skip_cwd)) if skip_cwd else ""

    def run(self):
        before = psutil.virtual_memory().available
        me = os.getpid()
        user = ""
        try:
            user = (psutil.Process(me).username() or "").split("\\")[-1].lower()
        except Exception:
            pass
        fg_pid = 0
        try:
            hwnd = user32.GetForegroundWindow()
            fpid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fpid))
            fg_pid = fpid.value
        except Exception:
            pass
        # 第一遍：收集候选并初始化 CPU 采样
        cands = []
        for p in psutil.process_iter(["pid", "name", "username"]):
            try:
                pid = p.info["pid"] or 0
                if pid in (me, fg_pid) or pid <= 4:
                    continue
                uname = (p.info["username"] or "").split("\\")[-1].lower()
                if user and uname != user:
                    continue          # 系统服务 / 其他用户 → 跳过
                try:
                    cwd = p.cwd() or ""
                except Exception:
                    cwd = ""
                if self.skip_cwd and cwd and os.path.normcase(cwd) == self.skip_cwd:
                    continue          # 桌宠 / 守护自己 → 跳过
                if (p.info["name"] or "").lower() == "explorer.exe":
                    continue          # 资源管理器跳过，避免桌面闪断
                p.cpu_percent(None)   # 初始化采样
                cands.append(p)
            except Exception:
                continue
        time.sleep(0.4)
        # 第二遍：修剪工作集
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_QUERY_INFORMATION = 0x0400
        trim_min = ctypes.c_size_t(-1)
        trim_max = ctypes.c_size_t(-1)
        trimmed = failed = 0
        for p in cands:
            try:
                if p.cpu_percent(None) > 15:
                    continue          # 高负载活跃进程 → 跳过
                h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION,
                                         False, p.info["pid"])
                if not h:
                    failed += 1
                    continue
                ok = kernel32.SetProcessWorkingSetSize(h, trim_min, trim_max)
                kernel32.CloseHandle(h)
                if ok:
                    trimmed += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        time.sleep(0.6)
        after = psutil.virtual_memory().available
        self.clean_done.emit({"freed_mb": max(0.0, (after - before) / 1048576),
                              "trimmed": trimmed, "failed": failed,
                              "before": before / 1048576, "after": after / 1048576})


class AskPopup(QWidget):
    """问爱丽丝：与 DeepSeek 聊天的小弹窗。"""
    W, H = 348, 470

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.history = []            # [(role, text)] role: user / aris / pending
        self.pending = False
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.W, self.H = fit_size(self.W, self.H, self)
        self.setFixedSize(self.W, self.H)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 50, 14, 14)
        lay.setSpacing(8)
        self.browser = QTextBrowser(self)
        self.browser.setOpenExternalLinks(False)
        lay.addWidget(self.browser, 1)
        row = QHBoxLayout()
        self.input = QLineEdit(self)
        self.input.setPlaceholderText("问爱丽丝点什么…（回车发送）")
        self.input.returnPressed.connect(self.send)
        row.addWidget(self.input, 1)
        self.send_btn = QPushButton("发送", self)
        self.send_btn.setFixedWidth(56)
        self.send_btn.clicked.connect(self.send)
        row.addWidget(self.send_btn)
        lay.addLayout(row)
        self.rebuild()

    def rebuild(self):
        self.setStyleSheet(
            "QLineEdit { background: %s; border: 1px solid %s; border-radius: 8px;"
            " padding: 6px; color: %s; }"
            "QPushButton { background: %s; border: none; border-radius: 8px;"
            " padding: 6px; color: %s; font-weight: bold; }"
            "QTextBrowser { background: transparent; border: none; }" % (
                "rgb(24,29,46)" if PAL["night"] else "rgb(242,246,252)",
                "rgba(96,116,165,130)" if PAL["night"] else "rgba(150,175,225,110)",
                PAL["ink"].name(),
                DS_BLUE.name(),
                "#FFFFFF"))
        self.rebuild_html()

    def rebuild_html(self):
        soft = PAL["ink_soft"].name()
        ink = PAL["ink"].name()
        parts = []
        for role, text in self.history:
            t = html_mod.escape(text).replace("\n", "<br>")
            if role == "user":
                parts.append('<p align="right"><b><font color="#F5A623">老师：</font></b>'
                             '<font color="%s">%s</font></p>' % (ink, t))
            elif role == "pending":
                parts.append('<p><i><font color="%s">爱丽丝思考中…</font></i></p>' % soft)
            else:
                parts.append('<p><b><font color="%s">爱丽丝：</font></b>'
                             '<font color="%s">%s</font></p>' % (ACCENT.name(), ink, t))
        if not parts:
            parts.append('<p><font color="%s">有什么想问爱丽丝的？'
                         '输入后回车发送～</font></p>' % soft)
        self.browser.setHtml("".join(parts))
        sb = self.browser.verticalScrollBar()
        sb.setValue(sb.maximum())

    def append(self, role, text=""):
        self.history.append((role, text))
        self.rebuild_html()

    def set_reply(self, text, ok):
        # 替换末尾的 pending
        for i in range(len(self.history) - 1, -1, -1):
            if self.history[i][0] == "pending":
                self.history[i] = ("aris", text if ok else "呜…出错了：%s" % text)
                break
        self.pending = False
        self.send_btn.setEnabled(True)
        self.rebuild_html()

    def send(self):
        text = self.input.text().strip()
        if not text or self.pending:
            return
        api_key = (self.window.cfg.get("deepseek_api_key") or "").strip()
        if not api_key:
            self.append("aris", "老师，先在设置里填入 DeepSeek API Key（sk-…），"
                                "爱丽丝才能连线知识网络哦。")
            return
        self.input.clear()
        self.append("user", text)
        self.append("pending", "")
        self.pending = True
        self.send_btn.setEnabled(False)
        msgs = [{"role": "system", "content": ASK_SYSTEM_PROMPT}]
        for role, t in self.history:
            if role == "user":
                msgs.append({"role": "user", "content": t})
            elif role == "aris":
                msgs.append({"role": "assistant", "content": t})
        self.window.start_ask(msgs[-21:])

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF_(0, 0, self.W, self.H), 16, 16)
        p.fillPath(path, PAL["panel_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(path)
        tf = QFont(FONT, 11)
        tf.setBold(True)
        p.setFont(tf)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(16, 32), "问爱丽丝")
        nf = QFont(FONT, 8)
        p.setFont(nf)
        fm_n = QFontMetrics(nf)
        note = "对话仅保存在本地"
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(self.W - 16 - fm_n.horizontalAdvance(note), 30), note)
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawLine(QPointF_(14, 42), QPointF_(self.W - 14, 42))


class ClipboardPopup(QWidget):
    """剪贴板 AI 助手：读取剪贴板文本，按模式调 DeepSeek 处理。"""
    W, H = 356, 470

    MODES = [("auto", "自动"), ("translate", "翻译"), ("summary", "总结"), ("explain", "解释")]
    PROMPTS = {
        "auto": "用户给你一段从剪贴板复制的文本。请自动判断：若以非中文为主，翻译成中文；"
                "若像程序报错/异常信息，解释原因与解决办法；若为长文（超过300字），提炼要点；"
                "否则简要说明内容是什么。回答保持简洁（200字以内）。",
        "translate": "把下面文本翻译成中文（若本身是中文则翻译成英文），只输出译文：",
        "summary": "把下面文本提炼成要点，不超过150字：",
        "explain": "用通俗语言解释下面文本；若是程序报错信息，解释原因与解决办法：",
    }

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.mode = "auto"
        self.last_text = ""
        self.last_mode = ""
        self.pending = False
        self.entries = []            # [(标题, 正文, 是否错误)]
        self._mode_rects = []
        self.last_result = ""
        self._copied = False
        self.pending_kind = None
        self.clip_context = ""
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.W, self.H = fit_size(self.W, self.H, self)
        self.setFixedSize(self.W, self.H)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 60, 14, 14)
        lay.setSpacing(6)
        self.browser = QTextBrowser(self)
        self.browser.setOpenExternalLinks(False)
        self.browser.setOpenLinks(False)
        self.browser.anchorClicked.connect(self._on_anchor)
        lay.addWidget(self.browser, 1)
        ask_row = QHBoxLayout()
        ask_row.setSpacing(6)
        self.ask_input = QLineEdit(self)
        self.ask_input.setPlaceholderText("针对结果继续提问…（回车发送）")
        self.ask_input.returnPressed.connect(self.ask_send)
        ask_row.addWidget(self.ask_input, 1)
        self.ask_btn = QPushButton("发送", self)
        self.ask_btn.setFixedWidth(52)
        self.ask_btn.clicked.connect(self.ask_send)
        ask_row.addWidget(self.ask_btn)
        lay.addLayout(ask_row)
        self.btn = QPushButton("📋 读取剪贴板并处理", self)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self.process)
        lay.addWidget(self.btn)
        self.rebuild()

    def rebuild(self):
        self.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; }"
            "QPushButton { background: %s; border: none; border-radius: 10px;"
            " padding: 8px; color: #FFFFFF; font-weight: bold; }"
            "QPushButton:hover { background: %s; }"
            "QPushButton:disabled { color: rgba(255,255,255,150); }" % (
                DS_BLUE.name(), DS_BLUE.lighter(115).name()))
        self.rebuild_html()

    def rebuild_html(self):
        soft = PAL["ink_soft"].name()
        ink = PAL["ink"].name()
        parts = []
        for title, body, is_err in self.entries:
            col = WARN.name() if is_err else ACCENT.name()
            b = html_mod.escape(body).replace("\n", "<br>")
            t_html = title
            if title.startswith("结果") and body:
                tip = "已复制 ✓" if self._copied else "复制"
                t_html += (' <a href="clip://copy" style="text-decoration:none;'
                           ' color:%s; font-size:8pt;">⧉ %s</a>' % (soft, tip))
            parts.append('<p><b><font color="%s">%s</font></b><br>'
                         '<font color="%s">%s</font></p>' % (col, t_html, ink, b))
        if not parts:
            parts.append('<p><font color="%s">点击下方按钮读取剪贴板～<br>'
                         '复制英文/报错/长文后效果最佳。</font></p>' % soft)
        self.browser.setHtml("".join(parts))
        sb = self.browser.verticalScrollBar()
        sb.setValue(sb.maximum())

    def process(self):
        if self.pending:
            return
        text = QApplication.clipboard().text().strip()
        if not text:
            self.entries = [("剪贴板是空的", "复制一些内容（英文、报错、长文…）后再点一次。", True)]
            self.rebuild_html()
            return
        self.last_text, self.last_mode = text, self.mode
        self.last_result = ""
        self._copied = False
        self.clip_context = text
        self.pending_kind = "clip"
        self.pending = True
        self.btn.setEnabled(False)
        self.entries = [("已读取 %d 个字符" % len(text),
                         text[:260] + ("…" if len(text) > 260 else ""), False),
                        ("爱丽丝思考中…", "", False)]
        self.rebuild_html()
        msgs = [{"role": "system", "content": ASK_SYSTEM_PROMPT},
                {"role": "user",
                 "content": self.PROMPTS[self.mode] + "\n\n" + text[:4000]}]
        self.window.run_ai_request(msgs, self.on_reply)

    def on_reply(self, text, ok):
        self.pending = False
        self.btn.setEnabled(True)
        self.ask_btn.setEnabled(True)
        if self.entries and self.entries[-1][0] == "爱丽丝思考中…":
            self.entries.pop()
        if self.pending_kind == "clip":
            title = "结果" if ok else "请求失败"
            if ok:
                self.last_result = text
        else:
            title = "爱丽丝" if ok else "请求失败"
        self.entries.append((title, text, not ok))
        self.rebuild_html()

    def ask_send(self):
        text = self.ask_input.text().strip()
        if not text or self.pending:
            return
        self.pending_kind = "question"
        self.pending = True
        self.ask_btn.setEnabled(False)
        self.entries.append(("老师", text, False))
        self.entries.append(("爱丽丝思考中…", "", False))
        self.rebuild_html()
        msgs = [{"role": "system", "content": ASK_SYSTEM_PROMPT}]
        if self.clip_context:
            msgs.append({"role": "user",
                         "content": "我复制的内容是：" + self.clip_context[:3000]})
            if self.last_result:
                msgs.append({"role": "assistant", "content": self.last_result})
        msgs.append({"role": "user", "content": text})
        self.window.run_ai_request(msgs, self.on_reply)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF_(0, 0, self.W, self.H), 16, 16)
        p.fillPath(path, PAL["panel_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(path)
        tf = QFont(FONT, 10)
        tf.setBold(True)
        p.setFont(tf)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(16, 30), "剪贴板 AI 助手")
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(self.W - 16 - QFontMetrics(p.font()).horizontalAdvance("每小时无需联网计数"),
                            30), "")
        # 模式切换条
        self._mode_rects = []
        x = 14
        p.setFont(QFont(FONT, 8))
        fm = QFontMetrics(p.font())
        for key, label in self.MODES:
            w = fm.horizontalAdvance(label) + 18
            rect = QRect(x, 36, w, 20)
            self._mode_rects.append((key, rect))
            selected = key == self.mode
            p.setPen(Qt.NoPen)
            p.setBrush(DS_BLUE if selected else PAL["btn_bg"])
            p.drawRoundedRect(QRectF_(rect), 10, 10)
            p.setPen(QPen(QColor(255, 255, 255) if selected else PAL["ink"]))
            p.drawText(QRectF_(rect), Qt.AlignCenter, label)
            x += w + 6
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawLine(QPointF_(14, 62), QPointF_(self.W - 14, 62))

    def _on_anchor(self, url):
        if url.toString() == "clip://copy" and self.last_result:
            QApplication.clipboard().setText(self.last_result)
            self._copied = True
            self.rebuild_html()

    def mousePressEvent(self, ev):
        for key, rect in self._mode_rects:
            if rect.contains(ev.pos()) and key != self.mode and not self.pending:
                self.mode = key
                self.rebuild()
                if self.last_text:
                    self.process()
                return


class QuickButtonBar(QWidget):
    """右键立绘弹出的圆弧按钮条：锚点=立绘左上角，按钮沿左上圆弧排列，便于扩展。"""

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.buttons = [("deepseek", "DeepSeek 用量"), ("ask", "问爱丽丝"),
                        ("clipboard", "剪贴板 AI"), ("clean", "整理内存"),
                        ("night", "夜间 / 日间模式")]
        self.BTN = 36
        # 在左上象限内尽量展开圆弧，使按钮保持间距的同时贴近立绘。
        # 8°~82° 比旧版 12°~76° 多出 10°，半径可由约 172px 收紧至约 128px。
        span = math.radians(74)
        step = span / max(1, len(self.buttons) - 1)
        d = max(94, (self.BTN + 5) / (2 * math.sin(step / 2)))
        self.R = d - self.BTN / 2
        self.setFixedSize(int(self.R + self.BTN + 9), int(self.R + self.BTN + 9))
        self._svg = None
        if QSvgRenderer is not None:
            try:
                path = os.path.join(ASSET_DIR, "deepseek.svg")
                with open(path, "r", encoding="utf-8") as f:
                    txt = f.read().replace('fill="#000"', 'fill="#FFFFFF"')
                self._svg = QSvgRenderer(txt.encode("utf-8"))
                if not self._svg.isValid():
                    self._svg = None
            except Exception:
                self._svg = None

    def _arc_rects(self):
        """按钮沿以锚点（右下角）为圆心的圆弧排布：从接近正上到接近正左。"""
        n = len(self.buttons)
        size = self.width()
        out = []
        for i, (key, tip) in enumerate(self.buttons):
            phi = 82 - 74 * (i / max(1, n - 1))
            rad = math.radians(phi)
            d = self.R + self.BTN / 2
            cx = size - d * math.cos(rad)
            cy = size - d * math.sin(rad)
            out.append((key, tip, QRect(int(cx - self.BTN / 2), int(cy - self.BTN / 2),
                                        self.BTN, self.BTN)))
        return out

    def button_rect(self, key):
        for k, _tip, r in self._arc_rects():
            if k == key:
                return r
        return QRect()

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        for key, _tip, r in self._arc_rects():
            cx, cy = r.center().x(), r.center().y()
            if key == "deepseek":
                p.setPen(Qt.NoPen)
                p.setBrush(DS_BLUE)
                p.drawEllipse(r)
                if self._svg is not None:
                    self._svg.render(p, QRectF_(r.adjusted(6, 6, -6, -6)))
                else:
                    draw_ds_whale(p, r.adjusted(8, 8, -8, -8))
            elif key == "clipboard":
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(31, 169, 160))
                p.drawEllipse(r)
                # 剪贴板：白色板夹 + 顶夹 + 文本行
                p.setBrush(QColor(255, 255, 255))
                p.drawRoundedRect(QRectF_(cx - 8, cy - 7, 16, 18), 3, 3)
                p.setBrush(QColor(220, 228, 240))
                p.drawRoundedRect(QRectF_(cx - 4, cy - 9.5, 8, 5), 2, 2)
                p.setBrush(QColor(31, 169, 160))
                for i, ly in enumerate((cy - 2, cy + 1.5, cy + 5)):
                    p.drawRoundedRect(QRectF_(cx - 5, ly, 10 - i * 2.5, 1.8), 0.9, 0.9)
            elif key == "clean":
                bgc = QColor(70, 80, 110) if PAL["night"] else QColor(252, 253, 255, 242)
                p.setPen(QPen(PAL["card_border"], 1))
                p.setBrush(bgc)
                p.drawEllipse(r)
                # 扫地机器人俯视图：浅蓝机身圆盘 + 深色描边
                p.setPen(QPen(QColor(61, 78, 117), 2))
                p.setBrush(QColor(157, 177, 214))
                p.drawEllipse(QPointF_(cx, cy + 0.5), 11, 11)
                # 前部防撞弧条
                p.setPen(QPen(QColor(61, 78, 117), 3, Qt.SolidLine, Qt.RoundCap))
                p.setBrush(Qt.NoBrush)
                p.drawArc(QRectF_(cx - 8, cy - 7.5, 16, 16), 15 * 16, 150 * 16)
                # 中心启动键
                p.setPen(Qt.NoPen)
                p.setBrush(ACCENT)
                p.drawEllipse(QPointF_(cx, cy + 1.5), 3, 3)
                # 底部滚刷
                p.setBrush(QColor(61, 78, 117))
                p.drawRoundedRect(QRectF_(cx - 4.5, cy + 7, 9, 2.4), 1.2, 1.2)
                # 右上角闪光 ✨
                p.setPen(QPen(QColor(255, 217, 102), 1.7, Qt.SolidLine, Qt.RoundCap))
                for sx, sy, ss in ((cx + 10, cy - 10, 2.6), (cx + 13.5, cy - 4.5, 1.8)):
                    p.drawLine(QPointF_(sx - ss, sy), QPointF_(sx + ss, sy))
                    p.drawLine(QPointF_(sx, sy - ss), QPointF_(sx, sy + ss))
            elif key == "ask":
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(123, 97, 255))
                p.drawEllipse(r)
                # 白色对话气泡 + 三个点
                p.setBrush(QColor(255, 255, 255))
                bubble = QPainterPath()
                bubble.addRoundedRect(QRectF_(cx - 11, cy - 9, 22, 15), 7, 7)
                bubble.moveTo(cx - 3, cy + 5)
                bubble.lineTo(cx - 1, cy + 11)
                bubble.lineTo(cx + 4, cy + 5)
                bubble.closeSubpath()
                p.drawPath(bubble)
                p.setBrush(QColor(123, 97, 255))
                for i in range(3):
                    p.drawEllipse(QPointF_(cx - 5 + i * 5, cy - 1.5), 1.7, 1.7)
            else:
                night = PAL["night"]
                bg = QColor(52, 60, 86) if night else QColor(252, 253, 255, 242)
                p.setPen(QPen(PAL["card_border"], 1))
                p.setBrush(bg)
                p.drawEllipse(r)
                if night:   # 夜间显示太阳，点击切回日间
                    sun = QColor(255, 184, 77)
                    p.setPen(QPen(sun, 2, Qt.SolidLine, Qt.RoundCap))
                    p.setBrush(sun)
                    p.drawEllipse(QPointF_(cx, cy), 5.6, 5.6)
                    for i in range(8):
                        ang = math.pi / 4 * i
                        p.drawLine(QPointF_(cx + math.cos(ang) * 8.2, cy + math.sin(ang) * 8.2),
                                   QPointF_(cx + math.cos(ang) * 11.2, cy + math.sin(ang) * 11.2))
                else:       # 日间显示月亮，点击进入夜间
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(245, 215, 110))
                    p.drawEllipse(QPointF_(cx - 1.2, cy), 8.5, 8.5)
                    p.setBrush(bg)
                    p.drawEllipse(QPointF_(cx + 3.4, cy - 2.8), 7.2, 7.2)

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return
        for key, _tip, r in self._arc_rects():
            if r.contains(ev.pos()):
                if key == "deepseek":
                    self.window.open_ds_popup()
                elif key == "ask":
                    self.window.open_ask_popup()
                elif key == "clipboard":
                    self.window.open_clipboard_popup()
                elif key == "clean":
                    self.window.start_clean()
                else:
                    self.window.toggle_night_mode()
                return

    def mouseReleaseEvent(self, _ev):
        pass


class DeepSeekPopup(QWidget):
    """DeepSeek 余额 / 消费 / tokens 数据小弹窗。"""
    W, H = 272, 288

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.W, self.H = fit_size(self.W, self.H, self)
        self.setFixedSize(self.W, self.H)
        self._refresh_rect = QRect(self.W - 44, 12, 28, 24)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF_(0, 0, self.W, self.H), 16, 16)
        p.fillPath(path, PAL["panel_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(path)
        f = QFont(FONT, 10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(16, 30), "DeepSeek 用量")
        p.setBrush(PAL["btn_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        rr = self._refresh_rect
        p.drawRoundedRect(QRectF_(rr.x(), rr.y(), rr.width(), rr.height()), 8, 8)
        p.setPen(QPen(PAL["ink"]))
        p.setFont(QFont(FONT, 10))
        p.drawText(QRectF_(rr.x(), rr.y(), rr.width(), rr.height()), Qt.AlignCenter, "↻")
        d = self.window.ds_data
        y = 58
        if not (self.window.cfg.get("deepseek_token") or "").strip():
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink"]))
            guide = ("方式一（推荐）：设置里填 API Key（sk-…）",
                     "    官方接口，稳定显示余额与消费。",
                     "方式二：粘贴网页 userToken",
                     "    可额外显示 tokens。获取：",
                     "    platform.deepseek.com 登录后按 F12，",
                     "    控制台输入 localStorage.getItem(\"userToken\")",
                     "    复制 value 引号里的内容粘贴到设置。",
                     "    平台会不定期更换令牌，失效后重新复制。",
                     "两者都填信息最全。每小时自动更新。")
            for line in guide:
                p.drawText(QPointF_(16, y), line)
                y += 20
            return
        if not d:
            p.setFont(QFont(FONT, 10))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(16, y + 10), "数据获取中…")
            return
        if not d.get("ok"):
            p.setFont(QFont(FONT, 9))
            lines = []
            if d.get("api_error"):
                lines.append(("API Key 无效：" + d["api_error"][:44], WARN))
            if d.get("token_expired"):
                lines.append(("网页令牌已过期，tokens 暂不可用", WARN))
                lines.append(("可重新复制 userToken，或改用 sk- API Key", PAL["ink_soft"]))
            elif d.get("token_error"):
                lines.append(("网页令牌异常：" + d["token_error"][:44], WARN))
            if not lines:
                lines.append(("获取失败：" + (d.get("error") or "未知错误"), WARN))
                lines.append(("请到设置里检查 API Key / userToken", PAL["ink_soft"]))
            yy = y
            for text, col in lines:
                p.setPen(QPen(col))
                p.drawText(QPointF_(16, yy), text)
                yy += 24
            return
        if not d.get("wallets"):
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(WARN))
            p.drawText(QPointF_(16, y), "API Key 请求失败：" + (d.get("api_error") or "未知错误"))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(16, y + 22), "请检查设置里的 API Key 是否正确")
            return
        wallets = d.get("wallets") or []
        cur = wallets[0]["currency"] if wallets else "CNY"
        total = sum(w["balance"] for w in wallets if w["currency"] == cur)
        topup = d.get("topup")
        if topup is None:
            topup = sum(w["balance"] for w in wallets if w["currency"] == cur and not w["bonus"])
        bonus = d.get("granted")
        if bonus is None:
            bonus = total - topup
        sym = "¥" if cur == "CNY" else (cur + " ")

        def row(label, value, color=PAL["ink"]):
            nonlocal y
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(16, y), label)
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(color))
            fm2 = QFontMetrics(p.font())
            p.drawText(QPointF_(self.W - 16 - fm2.horizontalAdvance(value), y), value)
            y += 26
        f16 = QFont(FONT, 15)
        f16.setBold(True)
        p.setFont(f16)
        p.setPen(QPen(PAL["ink"]))
        fm3 = QFontMetrics(f16)
        p.drawText(QPointF_(16, y + 8), "剩余余额")
        p.drawText(QPointF_(self.W - 16 - fm3.horizontalAdvance(f"{sym}{total:,.2f}"), y + 8),
                   f"{sym}{total:,.2f}")
        y += 36
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(16, y), f"充值 {sym}{topup:,.2f} · 赠送 {sym}{bonus:,.2f}")
        y += 24
        if "today_cost" in d:
            groups = d.get("today_cost_groups") or []
            gcur = groups[0]["currency"] if groups else cur
            gsym = "¥" if gcur == "CNY" else (gcur + " ")
            row("今日消费", f"{gsym}{d.get('today_cost', 0):,.2f}", color=ACCENT)
        elif "delta_today_cost" in d:
            row("今日消费(估算)", "~" + sym + f"{d.get('delta_today_cost', 0):,.2f}", color=ACCENT)
        else:
            row("今日消费", "—")
        row("今日 Tokens", f"{d['today_tokens']:,}" if "today_tokens" in d else "—")
        row("本月 Tokens", f"{d['month_tokens']:,}" if "month_tokens" in d else "—")
        if "total_cost" in d:
            row("累计消费", f"{sym}{d.get('total_cost', 0):,.2f}")
        p.setFont(QFont(FONT, 8))
        p.setPen(QPen(PAL["ink_soft"]))
        ts = time.strftime("%H:%M", time.localtime(d.get("updated", time.time())))
        p.drawText(QPointF_(16, self.H - 12), f"更新于 {ts} · 每小时自动更新")

    def mousePressEvent(self, ev):
        if self._refresh_rect.contains(ev.pos()):
            self.window.ds_worker.wake()


# ---------------- 快捷面板 ----------------
class QuickPanel(QWidget):
    W, H = 332, 540

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)

        self.setStyleSheet(self._panel_style())

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        # 顶栏
        head = QHBoxLayout()
        title = QLabel("爱丽丝的快捷面板")
        f = QFont(FONT, 11)
        f.setBold(True)
        title.setFont(f)
        head.addWidget(title)
        head.addStretch(1)
        close_btn = QToolButton(self)
        close_btn.setText("✕")
        close_btn.clicked.connect(self.hide)
        head.addWidget(close_btn)
        root.addLayout(head)

        # 待办
        self.todo_input = QLineEdit(self)
        self.todo_input.setPlaceholderText("回车添加待办…")
        self.todo_input.returnPressed.connect(self.add_todo)
        root.addWidget(self.todo_input)

        self.todo_area = QScrollArea(self)
        self.todo_area.setWidgetResizable(True)
        self.todo_area.setFrameShape(QFrame.NoFrame)
        self.todo_inner = QWidget(self.todo_area)
        self.todo_vbox = QVBoxLayout(self.todo_inner)
        self.todo_vbox.setContentsMargins(0, 0, 6, 0)
        self.todo_vbox.setSpacing(2)
        self.todo_vbox.addStretch(1)
        self.todo_area.setWidget(self.todo_inner)
        root.addWidget(self.todo_area, 1)

        clear_row = QHBoxLayout()
        self.clear_btn = QPushButton("清除已完成")
        self.clear_btn.setStyleSheet("border:none; background:transparent; color:rgb(79,140,255);")
        self.clear_btn.clicked.connect(self.clear_done)
        clear_row.addWidget(self.clear_btn)
        clear_row.addStretch(1)
        root.addLayout(clear_row)

        # 专注计时
        focus_row = QHBoxLayout()
        f = QFont(FONT, 10)
        f.setBold(True)
        self.focus_label = QLabel("专注计时")
        self.focus_label.setFont(f)
        focus_row.addWidget(self.focus_label)
        focus_row.addStretch(1)
        self.btn25 = QPushButton("25 分钟专注", self)
        self.btn50 = QPushButton("50 分钟专注", self)
        self.btn_stop = QPushButton("停止", self)
        self.btn_stop.hide()
        self.btn25.clicked.connect(lambda: self.start_focus(25))
        self.btn50.clicked.connect(lambda: self.start_focus(50))
        self.btn_stop.clicked.connect(self.stop_focus)
        focus_row.addWidget(self.btn25)
        focus_row.addWidget(self.btn50)
        focus_row.addWidget(self.btn_stop)
        root.addLayout(focus_row)

        self.focus_bar = QProgressBar(self)
        self.focus_bar.setFixedHeight(6)
        self.focus_bar.setTextVisible(False)
        self.focus_bar.hide()
        root.addWidget(self.focus_bar)

        # 底部页签：便签 | 启动 | 文件
        tabs = QHBoxLayout()
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        self.pages = QStackedWidget(self)
        for i, name in enumerate(("便签", "启动", "文件")):
            btn = QPushButton(name, self)
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            self.tab_group.addButton(btn, i)
            btn.clicked.connect(lambda _c, ix=i: self.pages.setCurrentIndex(ix))
            tabs.addWidget(btn)
        for b in self.tab_group.buttons():
            b.setStyleSheet(b.styleSheet() +
                            "QPushButton:checked { background: rgb(79,140,255); color: white; }")
        tabs.addStretch(1)
        root.addLayout(tabs)

        # 便签页
        note_page = QWidget(self)
        nv = QVBoxLayout(note_page)
        nv.setContentsMargins(0, 4, 0, 0)
        nv.setSpacing(4)
        self.note_edit = QTextEdit(note_page)
        self.note_edit.setPlaceholderText("随手记一点…30 分钟未修改会自动清空")
        self.note_edit.setFixedHeight(96)
        self.note_edit.textChanged.connect(self._note_changed)
        nv.addWidget(self.note_edit)
        self.note_hint = QLabel("", note_page)
        self.note_hint.setStyleSheet("color:rgb(120,132,158); font-size:10px;")
        nv.addWidget(self.note_hint)
        self.pages.addWidget(note_page)

        # 启动页
        launch_page = QWidget(self)
        self.launch_grid = QGridLayout(launch_page)
        self.launch_grid.setContentsMargins(0, 6, 0, 0)
        self.launch_grid.setSpacing(6)
        self.pages.addWidget(launch_page)

        # 文件页
        self.file_list = QListWidget(self)
        self.file_list.setFixedHeight(120)
        self.file_list.itemDoubleClicked.connect(
            lambda it: self._open_path(it.toolTip()))
        self.pages.addWidget(self.file_list)

        root.addWidget(self.pages)
        self.pages.setFixedHeight(140)

        self._focus_left = 0
        self._focus_total = 0
        self._focus_timer = QTimer(self)
        self._focus_timer.timeout.connect(self._focus_tick)
        self._note_ts = 0
        self._note_timer = QTimer(self)
        self._note_timer.timeout.connect(self._note_tick)
        self._note_timer.start(15000)
        self.W, self.H = fit_size(self.W, self.H, self, h_ratio=0.92, min_h=240)
        self.setFixedSize(self.W, self.H)
        self.load_todo()
        self.load_note()
        self.refresh_launch()

    def _panel_style(self):
        if PAL["night"]:
            return f"""
                QWidget {{ font-family: '{FONT}'; font-size: 12px; color: rgb(224,230,246); }}
                QLineEdit, QTextEdit, QPlainTextEdit, QListWidget {{
                    background: rgb(24,29,46); border: 1px solid rgba(96,116,165,130);
                    border-radius: 8px; padding: 5px; color: rgb(224,230,246); }}
                QPushButton {{ background: rgb(46,54,78); border: 1px solid rgba(96,116,165,130);
                    border-radius: 8px; padding: 5px 10px; color: rgb(224,230,246); }}
                QPushButton:hover {{ background: rgb(58,68,96); }}
                QToolButton {{ background: transparent; border: none; color: rgb(160,172,200); font-size: 15px; }}
                QProgressBar {{ background: rgb(52,60,86); border: none; border-radius: 3px; }}
                QProgressBar::chunk {{ background: rgb(79,140,255); border-radius: 3px; }}
            """
        return f"""
            QWidget {{ font-family: '{FONT}'; font-size: 12px; color: rgb(47,59,85); }}
            QLineEdit, QTextEdit, QPlainTextEdit, QListWidget {{
                background: rgb(242,246,252); border: 1px solid rgba(150,175,225,110);
                border-radius: 8px; padding: 5px; }}
            QPushButton {{ background: rgb(233,239,250); border: 1px solid rgba(150,175,225,110);
                border-radius: 8px; padding: 5px 10px; }}
            QPushButton:hover {{ background: rgb(219,231,250); }}
            QToolButton {{ background: transparent; border: none; color: rgb(120,132,158); font-size: 15px; }}
            QProgressBar {{ background: rgb(226,233,245); border: none; border-radius: 3px; }}
            QProgressBar::chunk {{ background: rgb(79,140,255); border-radius: 3px; }}
        """

    def rebuild_style(self):
        self.setStyleSheet(self._panel_style())

    # ---- 待办 ----
    def _todo_path(self):
        return os.path.join(DATA_DIR, "todo.json")

    def load_todo(self):
        try:
            with open(self._todo_path(), "r", encoding="utf-8") as f:
                self.todos = json.load(f).get("items", [])
        except Exception:
            self.todos = []
        self.refresh_todo()

    def _save_todo(self):
        try:
            with open(self._todo_path(), "w", encoding="utf-8") as f:
                json.dump({"items": self.todos}, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def add_todo(self):
        text = self.todo_input.text().strip()
        if text:
            self.todos.append({"text": text, "done": False, "ts": time.time()})
            self.todo_input.clear()
            self._save_todo()
            self.refresh_todo()

    def toggle_todo(self, idx):
        self.todos[idx]["done"] = not self.todos[idx]["done"]
        self._save_todo()
        self.refresh_todo()

    def del_todo(self, idx):
        del self.todos[idx]
        self._save_todo()
        self.refresh_todo()

    def clear_done(self):
        self.todos = [t for t in self.todos if not t["done"]]
        self._save_todo()
        self.refresh_todo()

    def refresh_todo(self):
        while self.todo_vbox.count() > 1:
            it = self.todo_vbox.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        done_n = 0
        for i, t in enumerate(self.todos):
            row = QWidget(self.todo_inner)
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 1, 0, 1)
            lay.setSpacing(4)
            cb = QCheckBox(t["text"], row)
            cb.setChecked(t["done"])
            if t["done"]:
                f = cb.font()
                f.setStrikeOut(True)
                cb.setFont(f)
                cb.setStyleSheet("color:rgb(152,162,179);")
                done_n += 1
            cb.stateChanged.connect(lambda _s, ix=i: self.toggle_todo(ix))
            lay.addWidget(cb, 1)
            x = QToolButton(row)
            x.setText("✕")
            x.clicked.connect(lambda _c=False, ix=i: self.del_todo(ix))
            lay.addWidget(x)
            self.todo_vbox.insertWidget(self.todo_vbox.count() - 1, row)
        n = len(self.todos) - done_n
        self.clear_btn.setVisible(done_n > 0)
        self.clear_btn.setText(f"清除已完成 · {done_n} 条")
        if not self.todos:
            tip = QLabel("今天还没有待办，加一条吧", self.todo_inner)
            tip.setStyleSheet("color:rgb(152,162,179); font-size:11px;")
            self.todo_vbox.insertWidget(0, tip)

    # ---- 专注计时 ----
    def start_focus(self, mins):
        self._focus_total = self._focus_left = mins * 60
        self.btn25.hide()
        self.btn50.hide()
        self.btn_stop.show()
        self.focus_bar.show()
        self.focus_bar.setRange(0, 100)
        self.focus_bar.setValue(0)
        self._focus_timer.start(1000)

    def stop_focus(self):
        self._focus_timer.stop()
        self._reset_focus_ui()

    def _reset_focus_ui(self):
        self.btn25.show()
        self.btn50.show()
        self.btn_stop.hide()
        self.focus_bar.hide()
        self.focus_label.setText("专注计时")

    def _focus_tick(self):
        self._focus_left -= 1
        m, s = divmod(max(0, self._focus_left), 60)
        self.focus_label.setText(f"● 专注中 {m:02d}:{s:02d}")
        self.focus_bar.setValue(int(100 * (1 - self._focus_left / max(1, self._focus_total))))
        if self._focus_left <= 0:
            self._focus_timer.stop()
            mins = self._focus_total // 60
            self._reset_focus_ui()
            self.window.on_focus_end(mins)

    # ---- 便签 ----
    def _note_path(self):
        return os.path.join(DATA_DIR, "note.json")

    def load_note(self):
        try:
            with open(self._note_path(), "r", encoding="utf-8") as f:
                d = json.load(f)
            self._note_ts = d.get("ts", 0)
            self.note_edit.blockSignals(True)
            self.note_edit.setPlainText(d.get("text", ""))
            self.note_edit.blockSignals(False)
        except Exception:
            self._note_ts = 0

    def _note_changed(self):
        self._note_ts = time.time()
        try:
            with open(self._note_path(), "w", encoding="utf-8") as f:
                json.dump({"text": self.note_edit.toPlainText(), "ts": self._note_ts}, f,
                          ensure_ascii=False)
        except OSError:
            pass

    def _note_tick(self):
        if not self._note_ts:
            return
        left = int(1800 - (time.time() - self._note_ts))
        if left <= 0:
            self.note_edit.clear()
            self._note_ts = 0
            self.note_hint.setText("便签已自动清空")
            return
        self.note_hint.setText(f"剩约 {max(1, left // 60)} 分钟自动清空")

    # ---- 启动 / 文件页 ----
    def refresh_launch(self):
        while self.launch_grid.count():
            it = self.launch_grid.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        items = self.window.cfg.get("quick_launch") or []
        if not items:
            tip = QLabel("在设置里添加快速启动项（最多 6 个）", self)
            tip.setStyleSheet("color:rgb(152,162,179); font-size:11px;")
            self.launch_grid.addWidget(tip, 0, 0, 1, 2)
            return
        for i, item in enumerate(items[:6]):
            btn = QPushButton(item.get("name") or "启动", self)
            btn.clicked.connect(lambda _c=False, p=item.get("path", ""): self._open_path(p))
            self.launch_grid.addWidget(btn, i // 2, i % 2)

    def set_files(self, files):
        self.file_list.clear()
        if not files:
            it = QListWidgetItem("暂无最近改动文件")
            it.setFlags(Qt.NoItemFlags)
            self.file_list.addItem(it)
            return
        for fp in files:
            it = QListWidgetItem("📄 " + os.path.basename(fp))
            it.setToolTip(fp)
            self.file_list.addItem(it)

    @staticmethod
    def _open_path(path):
        if path and os.path.exists(path):
            try:
                os.startfile(path)
            except OSError:
                pass

    # ---- 外观 ----
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF_(0, 0, self.width(), self.height()), 16, 16)
        p.fillPath(path, PAL["panel_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(path)

    def showEvent(self, ev):
        super().showEvent(ev)
        self.refresh_todo()
        self.refresh_launch()
        self.set_files(self.window.recent_files)


# ---------------- 详情窗口 ----------------
class WeatherDetail(QDialog):
    def __init__(self, window):
        super().__init__(None)
        self.setWindowTitle("天气详情")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setFixedWidth(260)
        v = QVBoxLayout(self)
        d = window.weather_card.data
        if not d:
            v.addWidget(QLabel("还没有天气数据"))
        else:
            head = QLabel(f"{d['city']} · 现在 {d['temp']}℃ {d['desc']}")
            f = head.font()
            f.setBold(True)
            head.setFont(f)
            v.addWidget(head)
            for day in d.get("daily", []):
                row = QHBoxLayout()
                icon = _WeatherIcon(day["kind"], self)
                icon.setFixedSize(34, 34)
                row.addWidget(icon)
                try:
                    wd = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][
                        time.strptime(day["date"], "%Y-%m-%d").tm_wday]
                except Exception:
                    wd = ""
                row.addWidget(QLabel(f"{day['date'][5:]} {wd}  {day['desc']}  {day['min']}~{day['max']}℃"))
                v.addLayout(row)
        btn = QPushButton("关闭", self)
        btn.clicked.connect(self.close)
        v.addWidget(btn)


class _WeatherIcon(QWidget):
    def __init__(self, kind, parent):
        super().__init__(parent)
        self.kind = kind

    def paintEvent(self, _ev):
        p = QPainter(self)
        draw_weather_icon(p, self.kind, self.width() / 2, self.height() / 2,
                          min(self.width(), self.height()) / 2 - 2)


class StatusDetail(QDialog):
    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.setWindowTitle("电脑状态")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.grid = QGridLayout(self)
        self.labels = {}
        for i, name in enumerate(("CPU", "内存", "交换分区", "磁盘", "上传", "下载", "开机于",
                                  "数据源")):
            self.grid.addWidget(QLabel(name + "："), i, 0)
            lb = QLabel("--")
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.labels[name] = lb
            self.grid.addWidget(lb, i, 1)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(2000)
        self.refresh()

    def refresh(self):
        d = self.window.last_stats
        try:
            import psutil as _ps
            src = "psutil %s" % _ps.__version__
        except Exception:
            src = "psutil 不可用"
        if not d:
            self.labels["数据源"].setText(src + "（尚未采集到数据）")
            return
        errs = d.get("errors") or {}
        if errs:
            src += " · 部分指标不可用：" + "、".join(errs.keys())
        self.labels["数据源"].setText(src)
        self.labels["CPU"].setText(f"{d.get('cpu', 0):.0f}%")
        self.labels["内存"].setText(
            f"{d.get('mem_used', 0) / 1024 ** 3:.1f} / {d.get('mem_total', 0) / 1024 ** 3:.1f} GB"
            f"（{d.get('mem', 0):.0f}%）")
        self.labels["交换分区"].setText(f"{d.get('swap', 0):.0f}%")
        self.labels["磁盘"].setText(f"{d.get('disk', 0):.0f}%")
        self.labels["上传"].setText(f"{d.get('net_sent', 0):.1f} KB/s")
        self.labels["下载"].setText(f"{d.get('net_recv', 0):.1f} KB/s")
        self.labels["开机于"].setText(time.strftime("%m-%d %H:%M", time.localtime(d.get("boot", 0))))


class TaskDetail(QWidget):
    """任务详情：与桌宠 UI 同风格的自绘卡片（跟随日/夜主题）。"""
    W, H = 348, 430
    TITLE_H = 44

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.scroll_y = 0
        self._close_rect = QRect()
        self._row_rects = []         # 已完成行（双击打开文件）
        self._dragging = False
        self._drag_y = 0
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.W, self.H = fit_size(self.W, self.H, self)
        self.setFixedSize(self.W, self.H)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(3000)

    def _refresh(self):
        if self.isVisible():
            self.update()

    def _place(self):
        g = self.window.frameGeometry()
        avail = avail_rect(self)
        x = g.left() - self.width() - 8
        if x < avail.left() + 4:
            x = min(g.right() + 8, avail.right() - self.width() - 4)
        y = max(avail.top() + 4, min(g.top() + 10, avail.bottom() - self.height() - 4))
        self.move(x, y)

    def wheelEvent(self, ev):
        self.scroll_y = max(0, min(self._max_scroll(),
                                   self.scroll_y - ev.angleDelta().y() // 120 * 26))
        self.update()

    def mousePressEvent(self, ev):
        if self._close_rect.contains(ev.pos()):
            self.hide()
            return
        if ev.button() == Qt.LeftButton:
            self._dragging = True
            self._drag_y = ev.globalPos().y()

    def mouseMoveEvent(self, ev):
        if self._dragging:
            self.scroll_y = max(0, min(self._max_scroll(),
                                       self.scroll_y - (ev.globalPos().y() - self._drag_y)))
            self._drag_y = ev.globalPos().y()
            self.update()

    def mouseReleaseEvent(self, _ev):
        self._dragging = False

    def mouseDoubleClickEvent(self, ev):
        for files, rect in self._row_rects:
            if rect.contains(ev.pos()) and files:
                QuickPanel._open_path(files[0])
                return

    # ---------- 数据 ----------
    def _active_rows(self):
        rows = []
        for t in self.window.task_summaries:
            ctx = self.window.task_ctx.get(t["key"], {})
            rows.append({"name": t["name"],
                         "mins": max(1, int(t["seconds"] // 60)),
                         "branch": ctx.get("branch") or "—",
                         "files": ctx.get("files", [])})
        return rows

    def _max_scroll(self):
        total = (self.TITLE_H + 30 + max(1, len(self._active_rows())) * 30 + 34
                 + 30 + max(1, len(self.window.history_today())) * 26 + 30)
        return max(0, total - (self.H - 8))

    # ---------- 绘制 ----------
    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF_(0, 0, self.W, self.H), 16, 16)
        p.fillPath(path, PAL["panel_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawPath(path)
        # 标题 + 关闭
        f = QFont(FONT, 10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QPointF_(16, 28), "任务详情")
        self._close_rect = QRect(self.W - 34, 10, 24, 24)
        p.setBrush(PAL["btn_bg"])
        p.setPen(QPen(PAL["card_border"], 1))
        p.drawRoundedRect(QRectF_(self._close_rect), 8, 8)
        p.setPen(QPen(PAL["ink"]))
        p.drawText(QRectF_(self._close_rect), Qt.AlignCenter, "✕")

        clip_top = self.TITLE_H
        p.setClipRect(QRectF_(4, clip_top, self.W - 8, self.H - clip_top - 4))
        y = clip_top + 10 - self.scroll_y

        # 进行中
        f9b = QFont(FONT, 9)
        f9b.setBold(True)
        p.setFont(f9b)
        p.setPen(QPen(ACCENT))
        p.drawText(QPointF_(16, y + 14), "进行中")
        y += 30
        act = self._active_rows()
        fm9 = QFontMetrics(QFont(FONT, 9))
        if not act:
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(16, y + 14), "当前没有进行中的任务")
            y += 30
        for t in act:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(53, 196, 111))
            p.drawEllipse(QPointF_(20, y + 10), 3.4, 3.4)
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink"]))
            p.drawText(QPointF_(30, y + 14), elide(fm9, t["name"], self.W - 60))
            p.setFont(QFont(FONT, 8))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(30, y + 27),
                       elide(fm9, f"已用 {t['mins']} 分 · 分支 {t['branch']}", self.W - 50))
            y += 30
        y += 10

        # 今日完成
        p.setFont(f9b)
        p.setPen(QPen(ACCENT))
        p.drawText(QPointF_(16, y + 14), "今日完成")
        y += 30
        hist = self.window.history_today()
        self._row_rects = []
        if not hist:
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink_soft"]))
            p.drawText(QPointF_(16, y + 14), "今天还没有完成的任务")
            y += 26
        for r in hist:
            if y + 26 > self.H - 26:
                break
            mark = "❌" if r.get("failed") else "✔"
            col = WARN if r.get("failed") else QColor(53, 196, 111)
            p.setFont(QFont(FONT, 9))
            p.setPen(QPen(PAL["ink"]))
            p.drawText(QPointF_(16, y + 14),
                       elide(fm9, f"{r.get('end', '')[11:16]}  {r.get('name', '')}", self.W - 130))
            p.setPen(QPen(col))
            p.drawText(QPointF_(self.W - 108, y + 14), f"{max(1, int(r.get('seconds', 0) / 60))}分 {mark}")
            row_rect = QRect(6, y, self.W - 12, 26)
            self._row_rects.append((r.get("files", []), row_rect))
            p.setPen(QPen(PAL["card_border"], 1))
            p.drawLine(QPointF_(14, y + 25), QPointF_(self.W - 14, y + 25))
            y += 26
        p.setClipping(False)
        # 底部提示 + 滚动条
        p.setFont(QFont(FONT, 7))
        p.setPen(QPen(PAL["ink_soft"]))
        p.drawText(QPointF_(16, self.H - 12), "每 3 秒自动刷新 · 双击已完成条目打开相关文件")
        mx = self._max_scroll()
        if mx > 0:
            track_h = self.H - clip_top - 10
            thumb_h = max(18, int(track_h * track_h / (track_h + mx)))
            thumb_y = clip_top + (track_h - thumb_h) * self.scroll_y // max(1, mx)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(120, 132, 158, 60))
            p.drawRoundedRect(QRectF_(self.W - 7, clip_top, 4, track_h), 2, 2)
            p.setBrush(PAL["ink_soft"])
            p.drawRoundedRect(QRectF_(self.W - 7, thumb_y, 4, thumb_h), 2, 2)


class TaskRecognitionDialog(QDialog):
    """查看当前识别结果，并维护降噪、忽略与任务命名规则。"""

    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self._rows = []
        self.setWindowTitle("任务识别中心 · Aris 桌宠")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.resize(720, 500)

        root = QVBoxLayout(self)
        tip = QLabel("任务需持续一段时间才会出现；临时 shell 和编译子进程不会写入历史。", self)
        tip.setWordWrap(True)
        root.addWidget(tip)

        self.table = QTableWidget(self)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(("任务名称", "进程", "工作目录", "已运行", "PID"))
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(1, 115)
        self.table.setColumnWidth(2, 310)
        self.table.setColumnWidth(3, 70)
        root.addWidget(self.table, 1)

        actions = QHBoxLayout()
        rename_btn = QPushButton("重命名并记住", self)
        rename_btn.clicked.connect(self.rename_selected)
        reset_btn = QPushButton("恢复原名", self)
        reset_btn.clicked.connect(self.reset_selected)
        ignore_btn = QPushButton("忽略该进程", self)
        ignore_btn.clicked.connect(self.ignore_selected)
        actions.addWidget(rename_btn)
        actions.addWidget(reset_btn)
        actions.addWidget(ignore_btn)
        actions.addStretch(1)
        root.addLayout(actions)

        opts = QGridLayout()
        opts.addWidget(QLabel("显示前等待"), 0, 0)
        self.delay_spin = QSpinBox(self)
        self.delay_spin.setRange(0, 120)
        self.delay_spin.setSuffix(" 秒")
        self.delay_spin.setValue(int(window.cfg.get("task_detect_delay", 8)))
        opts.addWidget(self.delay_spin, 0, 1)
        opts.addWidget(QLabel("写入历史的最短时长"), 0, 2)
        self.min_spin = QSpinBox(self)
        self.min_spin.setRange(0, 600)
        self.min_spin.setSuffix(" 秒")
        self.min_spin.setValue(int(window.cfg.get("task_min_seconds", 15)))
        opts.addWidget(self.min_spin, 0, 3)
        root.addLayout(opts)

        root.addWidget(QLabel("忽略的进程（每行一个，可在这里恢复）", self))
        self.ignore_edit = QPlainTextEdit(self)
        self.ignore_edit.setFixedHeight(76)
        self.ignore_edit.setPlainText("\n".join(window.cfg.get("task_ignore_processes", []) or []))
        root.addWidget(self.ignore_edit)

        foot = QHBoxLayout()
        status = QLabel("规则保存后约 3 秒生效，不会改动旧历史。", self)
        foot.addWidget(status)
        foot.addStretch(1)
        save_btn = QPushButton("保存设置", self)
        save_btn.clicked.connect(self.save_options)
        close_btn = QPushButton("关闭", self)
        close_btn.clicked.connect(self.close)
        foot.addWidget(save_btn)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(1500)
        self.refresh()

    def refresh(self):
        selected_key = None
        items = self.table.selectedItems()
        if items and items[0].row() < len(self._rows):
            selected_key = self._rows[items[0].row()].get("key")
        self._rows = list(self.window.task_summaries)
        self.table.setRowCount(len(self._rows))
        for row, task in enumerate(self._rows):
            secs = max(0, int(task.get("seconds", 0)))
            vals = (task.get("name", ""), task.get("raw_name", task.get("name", "")),
                    task.get("cwd", "") or "（无法读取）",
                    "%02d:%02d" % divmod(secs, 60),
                    ", ".join(str(x) for x in task.get("pids", [])))
            for col, value in enumerate(vals):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(row, col, item)
            if task.get("key") == selected_key:
                self.table.selectRow(row)

    def _selected(self):
        items = self.table.selectedItems()
        if not items:
            QMessageBox.information(self, "任务识别中心", "请先选择一个正在运行的任务。")
            return None
        row = items[0].row()
        return self._rows[row] if row < len(self._rows) else None

    def rename_selected(self):
        task = self._selected()
        if not task:
            return
        name, ok = QInputDialog.getText(self, "任务重命名", "以后将这个项目显示为：",
                                        QLineEdit.Normal, task.get("name", ""))
        name = name.strip()
        if not ok or not name:
            return
        process = task.get("raw_name", task.get("name", ""))
        cwd = task.get("cwd", "")
        rules = [r for r in self.window.cfg.get("task_name_rules", []) or []
                 if not (isinstance(r, dict) and
                         str(r.get("process", "")).lower() == str(process).lower() and
                         os.path.normcase(str(r.get("cwd", ""))) == os.path.normcase(str(cwd)))]
        rules.append({"process": process, "cwd": cwd, "name": name})
        self.window.cfg["task_name_rules"] = rules
        save_config(self.window.cfg)
        QTimer.singleShot(3200, self.refresh)

    def reset_selected(self):
        task = self._selected()
        if not task:
            return
        process = task.get("raw_name", task.get("name", ""))
        cwd = task.get("cwd", "")
        self.window.cfg["task_name_rules"] = [
            r for r in self.window.cfg.get("task_name_rules", []) or []
            if not (isinstance(r, dict) and
                    str(r.get("process", "")).lower() == str(process).lower() and
                    os.path.normcase(str(r.get("cwd", ""))) == os.path.normcase(str(cwd)))]
        save_config(self.window.cfg)

    def ignore_selected(self):
        task = self._selected()
        if not task:
            return
        process = str(task.get("raw_name", task.get("name", ""))).lower()
        ignored = [str(x).strip().lower() for x in
                   self.window.cfg.get("task_ignore_processes", []) or [] if str(x).strip()]
        if process and process not in ignored:
            ignored.append(process)
        self.window.cfg["task_ignore_processes"] = ignored
        self.ignore_edit.setPlainText("\n".join(ignored))
        save_config(self.window.cfg)

    def save_options(self):
        ignored = []
        for line in self.ignore_edit.toPlainText().splitlines():
            name = line.strip().lower()
            if name and name not in ignored:
                ignored.append(name)
        self.window.cfg["task_ignore_processes"] = ignored
        self.window.cfg["task_detect_delay"] = self.delay_spin.value()
        self.window.cfg["task_min_seconds"] = self.min_spin.value()
        save_config(self.window.cfg)
        QMessageBox.information(self, "任务识别中心", "识别设置已保存。")


class SettingsDialog(QDialog):
    def __init__(self, window):
        super().__init__(None)
        self.window = window
        self.setWindowTitle("设置 · Aris 桌宠")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.resize(430, 470)
        v = QVBoxLayout(self)
        form = QGridLayout()
        form.setVerticalSpacing(8)

        form.addWidget(QLabel("监控进程关键词（逗号分隔）"), 0, 0)
        self.kw_edit = QLineEdit(", ".join(window.cfg.get("watch_processes", [])), self)
        form.addWidget(self.kw_edit, 0, 1)

        self.cmdline_cb = QCheckBox("同时匹配命令行（长度≥5 的关键词）", self)
        self.cmdline_cb.setChecked(bool(window.cfg.get("match_cmdline")))
        form.addWidget(self.cmdline_cb, 1, 0, 1, 2)

        form.addWidget(QLabel("天气城市"), 2, 0)
        self.city_edit = QLineEdit(str(window.cfg.get("city", "")), self)
        self.city_edit.setPlaceholderText("留空 = 自动按 IP 定位")
        self.city_edit.setToolTip("留空时每次启动按 IP 自动定位；填入城市名则固定")
        form.addWidget(self.city_edit, 2, 1)

        form.addWidget(QLabel("宠物高度(px)"), 3, 0)
        self.height_spin = QSpinBox(self)
        self.height_spin.setRange(120, 500)
        self.height_spin.setSingleStep(10)
        self.height_spin.setValue(int(window.cfg.get("pet_height", 280)))
        form.addWidget(self.height_spin, 3, 1)

        form.addWidget(QLabel("任务日志路径（判定失败用）"), 4, 0)
        self.log_edit = QLineEdit(str(window.cfg.get("task_log_path", "")), self)
        form.addWidget(self.log_edit, 4, 1)

        form.addWidget(QLabel("快速启动项（每行：名称|路径）"), 5, 0)
        self.launch_edit = QPlainTextEdit(self)
        self.launch_edit.setFixedHeight(72)
        self.launch_edit.setPlainText("\n".join(
            f"{it.get('name', '')}|{it.get('path', '')}" for it in window.cfg.get("quick_launch", [])))
        form.addWidget(self.launch_edit, 5, 1)

        form.addWidget(QLabel("DeepSeek API Key（sk-，推荐）"), 6, 0)
        self.ds_api_key_edit = QLineEdit(str(window.cfg.get("deepseek_api_key", "")), self)
        self.ds_api_key_edit.setPlaceholderText("官方接口，稳定查询余额")
        form.addWidget(self.ds_api_key_edit, 6, 1)

        form.addWidget(QLabel("DeepSeek userToken"), 7, 0)
        self.ds_token_edit = QLineEdit(str(window.cfg.get("deepseek_token", "")), self)
        self.ds_token_edit.setPlaceholderText("网页令牌，可额外显示 tokens")
        form.addWidget(self.ds_token_edit, 7, 1)

        v.addLayout(form)

        self.cbs = {}
        toggles = [("show_weather", "显示天气卡"), ("show_status", "显示电脑状态栏"),
                   ("show_task_card", "显示任务卡"), ("show_music_card", "显示音乐卡"),
                   ("enable_quick_panel", "启用快捷面板（双击宠物）"),
                   ("allow_notify", "允许提醒通知"),
                   ("notify_on_task_done", "任务完成弹系统通知"),
                   ("fullscreen_fade", "全屏时自动淡出"),
                   ("autostart", "开机自动启动")]
        twin = QWidget(self)
        tv = QVBoxLayout(twin)
        tv.setContentsMargins(0, 6, 0, 0)
        for key, label in toggles:
            cb = QCheckBox(label, twin)
            cb.setChecked(bool(window.cfg.get(key)))
            self.cbs[key] = cb
            tv.addWidget(cb)
        v.addWidget(twin)

        row = QHBoxLayout()
        row.addStretch(1)
        ok = QPushButton("保存", self)
        ok.clicked.connect(self._save)
        cancel = QPushButton("取消", self)
        cancel.clicked.connect(self.close)
        row.addWidget(ok)
        row.addWidget(cancel)
        v.addLayout(row)

    def _save(self):
        cfg = self.window.cfg
        cfg["watch_processes"] = [w.strip() for w in
                                  self.kw_edit.text().replace("，", ",").split(",") if w.strip()]
        cfg["match_cmdline"] = self.cmdline_cb.isChecked()
        cfg["city"] = self.city_edit.text().strip()
        cfg["pet_height"] = self.height_spin.value()
        cfg["task_log_path"] = self.log_edit.text().strip()
        items = []
        for line in self.launch_edit.toPlainText().splitlines():
            if "|" in line:
                name, path = line.split("|", 1)
                if name.strip() and path.strip():
                    items.append({"name": name.strip(), "path": path.strip()})
        cfg["quick_launch"] = items[:6]
        cfg["deepseek_token"] = self.ds_token_edit.text().strip()
        cfg["deepseek_api_key"] = self.ds_api_key_edit.text().strip()
        for key, cb in self.cbs.items():
            cfg[key] = cb.isChecked()
        save_config(cfg)
        self.window.apply_settings()
        self.close()


# ---------------- 主窗口 ----------------
class PetWindow(QWidget):
    PAD = 8
    CHAR_W = 330
    CARD_W = 205
    BUBBLE_H = BubbleWidget.BUBBLE_H
    STRIP_H = StatusStrip.H

    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.LINES = load_lines()
        _apply_palette(bool(self.cfg.get("night_mode")))
        os.makedirs(DATA_DIR, exist_ok=True)
        self._single_instance()

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("Aris 桌宠")

        # 状态
        self.task_summaries = []
        self.task_ctx = {}
        self.known_tasks = set()
        self.recent_files = []
        self.last_stats = {}
        self.weather_data = None
        self.last_done_ts = 0.0
        self._today_count = 0
        self.music_playing = False
        self.music_track_loaded = False
        self._last_text = ""
        self._away = False
        self._active_since = time.time()
        self._sit_played = False
        self._greeted = False
        self._last_idle_speak = 0.0
        self._last_work_speak = 0.0
        self._music_spoken = False
        self._click_through = False
        self._drag_offset = None
        self._pending_poke = None
        self._suppress_poke_until = 0.0
        self.reactions = ReactionController()
        self._reaction_timer = QTimer(self)
        self._reaction_timer.setSingleShot(True)
        self._reaction_timer.setTimerType(Qt.PreciseTimer)
        self._reaction_timer.timeout.connect(self._finish_reaction)
        self._next_ambient_reaction = time.monotonic() + random.uniform(600, 900)

        # 子部件
        self.bubble = BubbleWidget(self)
        self.canvas = PetCanvas(self)
        self.strip = StatusStrip(self)
        self.weather_card = WeatherCard(self)
        self.music_card = MusicCard(self)
        self.task_card = TaskCard(self)
        self.panel = QuickPanel(self)
        self.ds_bar = None
        self.ds_popup = None
        self.ds_data = None
        self.ask_popup = None
        self.ask_thread = None
        self.clip_popup = None
        self.clip_thread = None
        self.clean_worker = None
        self.tray = QSystemTrayIcon(QIcon(tray_pixmap()), self)
        self._detail_windows = {}

        self._relayout()
        self._restore_pos()
        self._init_threads()
        self._today_count = self.task_worker.count_today()
        self._init_tray()

        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self._on_tick)
        self.tick_timer.start(1000)

        self.fs_timer = QTimer(self)
        self.fs_timer.timeout.connect(self._check_fullscreen)
        self.fs_timer.start(2000)

        self.bubble_timer = QTimer(self)
        self.bubble_timer.setSingleShot(True)
        self.bubble_timer.timeout.connect(self._hide_bubble)

        QApplication.instance().installEventFilter(self)

        self._sync_visual_state()
        QTimer.singleShot(600, lambda: self.speak_auto("greet"))

    # ---------- 单实例 ----------
    def _single_instance(self):
        """用命名互斥体保证单实例：内核维护、进程退出即释放，不受 PID 复用影响。"""
        self._mutex = None
        try:
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                             ctypes.c_wchar_p]
            h = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            err = kernel32.GetLastError()
            if h and err == 183:            # ERROR_ALREADY_EXISTS：已有实例
                _log(ERROR_LOG, "已有桌宠实例在运行（互斥体存在），本次启动退出")
                raise SystemExit(0)
            self._mutex = h                 # 持有到进程结束
        except SystemExit:
            raise
        except Exception as e:
            # 极端环境下互斥体不可用：回退到 PID 判断
            _log(ERROR_LOG, "互斥体不可用，回退 PID 判断: %s" % e)
            try:
                with open(PID_PATH, "r", encoding="utf-8") as f:
                    old_pid = int(f.read().strip() or 0)
                if old_pid != os.getpid() and pid_alive(old_pid):
                    _log(ERROR_LOG, "已有一只桌宠在运行，本次启动退出")
                    raise SystemExit(0)
            except SystemExit:
                raise
            except Exception:
                pass
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        for _ in range(4):                 # 删除可能被杀软短暂占用，重试几次
            try:
                os.remove(EXIT_FLAG)
                break
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(0.3)

    # ---------- 布局 ----------
    def _visible_cards(self):
        cards = []
        if self.cfg.get("show_weather"):
            cards.append(self.weather_card)
        if self.cfg.get("show_music_card") and (self.music_playing or self.music_track_loaded):
            # 客户端在放或已加载曲目就显示；暂停保留卡片，客户端退出才收起
            cards.append(self.music_card)
        if self.cfg.get("show_task_card") and (self.task_summaries or
                                               time.time() - self.last_done_ts < 45):
            cards.append(self.task_card)
        return cards

    def _relayout(self):
        avail = avail_rect(self)
        show_strip = bool(self.cfg.get("show_status"))
        reserve = self.BUBBLE_H + 8 + (self.STRIP_H + 2 if show_strip else 4)
        # 立绘高度：下限 120，且整窗高度不超出屏幕可用高度
        max_content = max(150, avail.height() - reserve - 6)
        char_h = int(self.cfg.get("pet_height", 280))
        char_h = max(120, min(char_h, max_content - 4))
        cards = self._visible_cards()
        cards_h = sum(c.H for c in cards) + 6 * (len(cards) - 1) if cards else 0
        content_h = max(char_h + 4, min(cards_h, max_content))
        w = self.PAD + self.CHAR_W + self.PAD
        if cards:
            w += self.CARD_W + self.PAD
        if w > avail.width():          # 屏幕过窄：隐藏侧栏卡片，保证立绘完整
            cards = []
            cards_h = 0
            w = self.PAD + self.CHAR_W + self.PAD
        h = self.BUBBLE_H + content_h + 8 + (self.STRIP_H + 2 if show_strip else 4)
        self.setFixedSize(w, h)
        self.bubble.setGeometry(0, 0, w, self.BUBBLE_H)
        self.canvas.setGeometry(self.PAD, self.BUBBLE_H, self.CHAR_W, char_h)
        x = self.PAD + self.CHAR_W + self.PAD
        y = self.BUBBLE_H + max(0, (content_h - cards_h) // 2)
        for c in (self.weather_card, self.music_card, self.task_card):
            c.hide()
        for c in cards:
            c.setGeometry(x, y, self.CARD_W, c.H)
            c.show()
            y += c.H + 6
        self.strip.setGeometry(0, h - self.STRIP_H - 2, w, self.STRIP_H)
        self.strip.setVisible(show_strip)
        self.bubble.tail_x = self.PAD + self.CHAR_W * 0.42
        if self.panel.isVisible():
            self._place_panel()

    def _restore_pos(self):
        pos = self.cfg.get("pos")
        if isinstance(pos, list) and len(pos) == 2:
            self.move(int(pos[0]), int(pos[1]))     # 先就位，再取该屏工作区
        avail = avail_rect(self)
        if isinstance(pos, list) and len(pos) == 2:
            x, y = int(pos[0]), int(pos[1])
        else:
            x = avail.right() - self.width() - 40
            y = avail.bottom() - self.height() - 60
        self.move(max(avail.left(), min(x, avail.right() - self.width())),
                  max(avail.top(), min(y, avail.bottom() - self.height())))

    def _clamp_pos(self):
        avail = avail_rect(self)
        x, y = self.x(), self.y()
        nx = max(avail.left(), min(x, avail.right() - self.width()))
        ny = max(avail.top(), min(y, avail.bottom() - self.height()))
        if (nx, ny) != (x, y):
            self.move(nx, ny)
        self.cfg["pos"] = [self.x(), self.y()]
        save_config(self.cfg)

    # ---------- 线程 ----------
    def _init_threads(self):
        self.weather_worker = services.WeatherWorker(self.cfg.get("city", ""))
        self.weather_worker.weather.connect(self._on_weather)
        self.weather_worker.start()

        self.sys_worker = services.SysWorker(ERROR_LOG)
        self.sys_worker.stats.connect(self._on_stats)
        self.sys_worker.start()

        self.task_worker = services.TaskWorker(self.cfg, DATA_DIR, APP_DIR)
        self.task_worker.tasks_changed.connect(self._on_tasks)
        self.task_worker.task_done.connect(self._on_task_done)
        self.task_worker.context_ready.connect(self._on_task_ctx)
        self.task_worker.start()

        self.music_worker = MusicWorker(DATA_DIR)
        self.music_worker.track_changed.connect(self._on_track)
        self.music_worker.playing_changed.connect(self._on_playing)
        self.music_worker.progress_changed.connect(self.music_card.set_progress)
        self.music_worker.cover_ready.connect(self.music_card.set_cover)
        self.music_worker.track_meta.connect(self._on_track_meta)
        self.music_worker.start()

        self.ds_worker = DeepSeekWorker(self.cfg)
        self.ds_worker.ds_updated.connect(self._on_ds_updated)
        self.ds_worker.start()

    def stop_threads(self):
        if getattr(self, "clean_worker", None):
            try:
                self.clean_worker.wait(2000)
            except Exception:
                pass
        for w in (self.weather_worker, self.sys_worker, self.task_worker,
                  self.music_worker, self.ds_worker):
            try:
                w.stop()
                w.wait(1500)
            except Exception:
                pass

    # ---------- 托盘 ----------
    def showEvent(self, ev):
        super().showEvent(ev)
        try:
            wh = self.windowHandle()
            if wh is not None and not getattr(self, "_screen_hooked", False):
                wh.screenChanged.connect(lambda *_: self._relayout())
                self._screen_hooked = True
        except Exception:
            pass

    def _init_tray(self):
        menu = QMenu()
        menu.addAction("快捷面板", self.toggle_panel)
        menu.addAction("任务详情", self.show_task_detail)
        menu.addAction("任务识别中心", self.show_task_recognition)
        menu.addAction("天气详情", self.show_weather_detail)
        menu.addAction("电脑状态详情", self.show_status_detail)
        state_menu = menu.addMenu("角色状态")
        self.state_action_group = QActionGroup(state_menu)
        self.state_action_group.setExclusive(True)
        current_state = self.cfg.get("pet_state", "auto")
        if current_state not in ("auto", "idle", "work"):
            current_state = "auto"
            self.cfg["pet_state"] = current_state
        for key, label in (("auto", "自动切换"),
                           ("idle", "休息 · 打游戏机"),
                           ("work", "工作 · 敲键盘")):
            action = QAction(label, self.state_action_group, checkable=True)
            action.setData(key)
            action.setChecked(key == current_state)
            state_menu.addAction(action)
        self.state_action_group.triggered.connect(
            lambda action: self._set_manual_state(str(action.data())))
        reactions_menu = menu.addMenu("互动动作")
        for key, spec in REACTIONS.items():
            reactions_menu.addAction(spec['label'],
                                     lambda _checked=False, name=key: self._start_reaction(name, explicit=True))
        menu.addSeparator()
        act_set = menu.addAction("设置", self.show_settings)
        self.quiet_action = QAction("安静模式", menu, checkable=True)
        self.quiet_action.setChecked(bool(self.cfg.get("quiet")))
        self.quiet_action.toggled.connect(self._set_quiet)
        menu.addAction(self.quiet_action)
        menu.addSeparator()
        menu.addAction("退出", self.exit_pet)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Aris 桌宠")
        self.tray.activated.connect(self._on_tray)
        self.tray.show()

    def _on_tray(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle_panel()

    def _set_quiet(self, on):
        self.cfg["quiet"] = bool(on)
        save_config(self.cfg)
        self.speak_manual("quiet_on" if on else "quiet_off")

    # ---------- 台词 ----------
    def _fmt_line(self, cat, **fmt):
        lines = self.LINES.get(cat) or []
        if not lines:
            return None
        text = random.choice(lines)
        if text == self._last_text and len(lines) > 1:
            text = random.choice([t for t in lines if t != text])
        ctx = dict(fmt)
        if self.task_summaries:
            ctx.setdefault("task", self.task_summaries[0]["name"])
        if self.weather_data:
            ctx.setdefault("temp", self.weather_data.get("temp", "?"))
            ctx.setdefault("city", self.weather_data.get("city", self.cfg.get("city", "")))
            ctx.setdefault("desc", self.weather_data.get("desc", ""))
        try:
            text = text.format(**ctx)
        except (KeyError, IndexError):
            pass
        return text

    def _hide_bubble(self):
        self.bubble.say("", self.bubble.tail_x)

    def _show_line(self, text):
        if not text:
            return
        self._last_text = text
        self.bubble.say(text, self.bubble.tail_x)
        self.bubble_timer.start(min(9000, int(3200 + len(text) * 70)))

    def speak_auto(self, cat, **fmt):
        if self.cfg.get("quiet"):
            return
        self._show_line(self._fmt_line(cat, **fmt))

    def speak_manual(self, cat, **fmt):
        self._show_line(self._fmt_line(cat, **fmt))

    # ---------- 心跳 ----------
    def _on_tick(self):
        if not self._greeted:
            self._greeted = True
        now = time.time()
        idle = idle_seconds()
        self._sync_visual_state(idle)
        self._maybe_ambient_reaction(idle)
        self.task_card.set_task(
            self.task_summaries[0]["name"] if self.task_summaries else "",
            self.task_summaries[0]["seconds"] / 60 if self.task_summaries else 0,
            self._today_count)
        want_task_visible = bool(self.cfg.get("show_task_card") and
                                 (self.task_summaries or time.time() - self.last_done_ts < 45))
        if want_task_visible != self.task_card.isVisible():
            self._relayout()
        # 输入空闲检测
        if not self._away and idle > 900:
            self._away = True
            self.speak_auto("away", mins=int(idle // 60))
        elif self._away and idle < 60:
            self._away = False
            self._active_since = now
            self._sit_played = False
        if not self._away and not self._sit_played and \
                now - self._active_since > 2700 and idle < 120:
            self._sit_played = True
            if not self.cfg.get("quiet"):
                self._start_reaction("stretch")
            self.speak_auto("sit_long", mins=int((now - self._active_since) // 60))
        if self.cfg.get("quiet"):
            return
        # 台词节奏
        if self.task_summaries:
            if now - self._last_work_speak > 180:
                self._last_work_speak = now
                mins = int(self.task_summaries[0]["seconds"] // 60)
                self.speak_auto("task_timeout" if mins > 15 else "work",
                                mins=max(1, mins))
        elif now - self._last_idle_speak > 300:
            self._last_idle_speak = now
            wd = self.weather_data
            if wd and wd.get("temp", 25) >= 30:
                self.speak_auto("hot", temp=wd["temp"])
            elif wd and wd.get("temp", 20) <= 8:
                self.speak_auto("cold", temp=wd["temp"])
            elif wd:
                self.speak_auto(f"weather_{wd['kind']}")
            else:
                self.speak_auto("idle")

    def _check_fullscreen(self):
        if not self.cfg.get("fullscreen_fade"):
            return
        ours = {int(self.winId())}
        if self.panel.isVisible():
            try:
                ours.add(int(self.panel.winId()))
            except Exception:
                pass
        fs = foreground_fullscreen(ours)
        if fs and not self._click_through:
            self._click_through = True
            self._fade_to(0.0)
        elif not fs and self._click_through:
            self._click_through = False
            self.setWindowFlag(Qt.WindowTransparentForInput, False)
            self.show()
            self._fade_to(1.0)

    def _fade_to(self, v):
        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(400)
        self._anim.setStartValue(self.windowOpacity())
        self._anim.setEndValue(v)
        self._anim.start()
        if v == 0.0:
            self._anim.finished.connect(lambda: (
                self.setWindowFlag(Qt.WindowTransparentForInput, True), self.show()))

    # ---------- 拖拽 / 点击 ----------
    def drag_begin(self, gpos):
        self._drag_offset = gpos - self.frameGeometry().topLeft()

    def drag_move(self, gpos):
        if self._drag_offset is None:
            return
        self.move(gpos - self._drag_offset)
        if self.panel.isVisible():
            self._place_panel()
        if self.ds_bar and self.ds_bar.isVisible():
            self._place_ds_bar()
            if self.ds_popup and self.ds_popup.isVisible():
                self._place_ds_popup()

    def drag_end(self, dragged):
        self._drag_offset = None
        if dragged:
            self._clamp_pos()
            return
        if time.monotonic() < self._suppress_poke_until:
            return
        # 未拖动 → 视为戳一下（延迟 280ms，等双击）
        if self._pending_poke:
            self._pending_poke.stop()
        else:
            self._pending_poke = QTimer(self)
            self._pending_poke.setSingleShot(True)
            self._pending_poke.timeout.connect(self._on_pet_poke)
        self._pending_poke.start(280)

    def _on_pet_poke(self):
        self._start_reaction("poke")
        self.speak_manual("poke")

    def on_pet_double_click(self):
        self._suppress_poke_until = time.monotonic() + 0.4
        if self._pending_poke:
            self._pending_poke.stop()
        if self.cfg.get("enable_quick_panel"):
            self.toggle_panel()
        else:
            self._on_pet_poke()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.drag_begin(ev.globalPos())

    def mouseMoveEvent(self, ev):
        if self._drag_offset is not None:
            self.drag_move(ev.globalPos())

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self._drag_offset is not None:
            dragged = (ev.globalPos() - self.frameGeometry().topLeft() -
                       self._drag_offset).manhattanLength() > 6
            self.drag_end(dragged)

    def mouseDoubleClickEvent(self, ev):
        self.on_pet_double_click()

    # ---------- 面板 ----------
    def toggle_panel(self):
        if self.panel.isVisible():
            self.panel.hide()
            return
        if not self.cfg.get("enable_quick_panel"):
            return
        self._place_panel()
        self.panel.show()
        self.panel.raise_()
        self.speak_manual("panel_open")

    def _place_panel(self):
        avail = avail_rect(self)
        px = self.x() + self.width() + 6
        if px + self.panel.W > avail.right():
            px = self.x() - self.panel.W - 6
        px = max(avail.left(), min(px, avail.right() - self.panel.W))
        py = max(avail.top(), min(self.y(), avail.bottom() - self.panel.H))
        self.panel.move(px, py)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.MouseButtonPress:
            gp = ev.globalPos()
            if self.panel.isVisible() and \
                    not self.panel.frameGeometry().contains(gp) and \
                    not self.frameGeometry().contains(gp):
                self.panel.hide()
            for w in (self.ds_bar, self.ds_popup, self.ask_popup, self.clip_popup):
                if w and w.isVisible() and not w.frameGeometry().contains(gp):
                    w.hide()
        return False

    # ---------- 信号处理 ----------
    def _on_weather(self, d):
        self.weather_data = d
        self.weather_card.set_data(d)

    def _on_stats(self, d):
        self.last_stats = d
        self.strip.set_stats(d)

    def _on_tasks(self, summaries):
        changed = False
        for t in summaries:
            if t["key"] not in self.known_tasks:
                self.known_tasks.add(t["key"])
                changed = True
                if not self.cfg.get("quiet"):
                    self.speak_auto("task_start", task=t["name"])
        for gone in [k for k in self.known_tasks if all(k != t["key"] for t in summaries)]:
            self.known_tasks.discard(gone)
        self.task_summaries = summaries
        self._relayout()

    def _on_task_ctx(self, payload):
        self.task_ctx[payload["key"]] = payload["ctx"]
        for fp in payload["ctx"].get("files", []):
            if fp not in self.recent_files:
                self.recent_files.insert(0, fp)
        self.recent_files = self.recent_files[:20]
        if self.panel.isVisible():
            self.panel.set_files(self.recent_files)

    def _on_task_done(self, rec):
        self.last_done_ts = time.time()
        self._today_count = rec.get("count_today", self._today_count + 1)
        mins = rec.get("seconds", 0) / 60
        cat = "task_fail" if rec.get("failed") else \
            ("task_done_long" if mins >= 15 else "task_done_short")
        self._start_reaction("error" if rec.get("failed") else "celebrate")
        self.speak_auto(cat, task=rec.get("name", "?"), mins=max(1, int(mins)))
        if self.cfg.get("allow_notify") and self.cfg.get("notify_on_task_done"):
            self.tray.showMessage(
                "任务完成" if not rec.get("failed") else "任务失败",
                f"「{rec.get('name', '?')}」用时 {max(1, int(mins))} 分钟",
                QSystemTrayIcon.Information, 4000)
        self._relayout()

    def _on_track(self, artist, song):
        self.music_card.set_track(artist, song)
        loaded = bool(song)
        if loaded != self.music_track_loaded:
            self.music_track_loaded = loaded
            self._relayout()

    def _on_playing(self, playing):
        self.music_playing = playing
        self.music_card.set_state(playing)
        if playing and not self._music_spoken and not self.cfg.get("quiet"):
            self._music_spoken = True
            self.speak_auto("music")
        self._relayout()

    def on_focus_end(self, mins):
        self._start_reaction("celebrate")
        self.speak_auto("focus_end", mins=mins)
        if self.cfg.get("allow_notify"):
            self.tray.showMessage("专注完成", f"恭喜！{mins} 分钟专注结束啦～",
                                  QSystemTrayIcon.Information, 4000)

    def _base_visual_state(self, idle=None):
        selected = self.cfg.get("pet_state", "auto")
        if selected in ("idle", "work"):
            return selected
        if self.task_summaries:
            return "work"
        if self.music_playing:
            return "music"
        idle = idle_seconds() if idle is None else idle
        hour = time.localtime().tm_hour
        if (hour >= 23 or hour < 6) and idle >= 60:
            return "sleepy"
        return "rest" if idle >= 300 else "idle"

    def _sync_visual_state(self, idle=None):
        self.canvas.set_state(self.reactions.visual_state(self._base_visual_state(idle)))

    def _start_reaction(self, name, explicit=False):
        # Use the visible scene, including when a task-completion signal arrives
        # just after the task list changed. A reaction never changes pet_state.
        base = scene_for(self.canvas.state)
        if name + "_" + base not in self.canvas.animation.clips:
            return False
        reaction = self.reactions.start(name, base, explicit=explicit)
        if reaction is None:
            return False
        self.canvas.set_state(reaction.clip, restart=True)
        self._reaction_timer.start(max(1, math.ceil((reaction.ends - time.monotonic()) * 1000)))
        return True

    def _finish_reaction(self):
        reaction = self.reactions.current()
        if reaction:
            self._reaction_timer.start(max(1, math.ceil((reaction.ends - time.monotonic()) * 1000)))
        else:
            self._sync_visual_state()

    def _maybe_ambient_reaction(self, idle):
        now = time.monotonic()
        if (now < self._next_ambient_reaction or self.reactions.current()
                or self.cfg.get("quiet") or idle >= 300
                or not self.isVisible() or self.windowOpacity() < 0.1
                or self._drag_offset is not None or self.panel.isVisible()):
            return
        candidates = ["drink", "stretch"]
        if any(task.get("seconds", 0) >= 180 for task in self.task_summaries):
            candidates.append("think")
        random.shuffle(candidates)
        for name in candidates:
            if self._start_reaction(name):
                break
        self._next_ambient_reaction = now + random.uniform(600, 1200)

    def _set_manual_state(self, state):
        """固定休息/工作状态，或恢复由任务、音乐和空闲时间自动决定。"""
        state = state if state in ("idle", "work") else "auto"
        self.cfg["pet_state"] = state
        save_config(self.cfg)
        self.reactions.cancel()
        self._reaction_timer.stop()
        self._sync_visual_state()

    # ---------- DeepSeek ----------
    def _on_ds_updated(self, d):
        self.ds_data = d
        if self.ds_popup and self.ds_popup.isVisible():
            self.ds_popup.update()

    def toggle_ds_bar(self):
        if self.ds_bar is None:
            self.ds_bar = QuickButtonBar(self)
        if self.ds_bar.isVisible():
            self.ds_bar.hide()
            if self.ds_popup and self.ds_popup.isVisible():
                self.ds_popup.hide()
            return
        self._place_ds_bar()
        self.ds_bar.show()
        self.ds_bar.raise_()

    def _place_ds_bar(self):
        # 圆弧按钮条：右下角伸入立绘边缘，避免按钮漂在角色左上方太远。
        anchor = self.frameGeometry().topLeft() + QPoint(self.PAD + 24, self.BUBBLE_H + 24)
        avail = avail_rect(self)
        x = min(anchor.x() - self.ds_bar.width(), avail.right() - self.ds_bar.width())
        y = min(anchor.y() - self.ds_bar.height(), avail.bottom() - self.ds_bar.height())
        self.ds_bar.move(max(avail.left() + 4, x), max(avail.top() + 4, y))

    def open_ds_popup(self):
        if self.ds_popup is None:
            self.ds_popup = DeepSeekPopup(self)
        d = self.ds_data
        if not d or time.time() - (d.get("updated") or 0) > 600:
            self.ds_worker.wake()
        self._place_ds_popup()
        self.ds_popup.show()
        self.ds_popup.raise_()

    def _place_ds_popup(self):
        if not self.ds_bar:
            return
        # 以 DeepSeek 按钮为锚：弹窗在其左侧弹出、与按钮垂直居中
        br = self.ds_bar.button_rect("deepseek")
        gtop = self.ds_bar.frameGeometry().topLeft()
        gb = QRect(gtop + br.topLeft(), br.size())
        avail = avail_rect(self)
        x = gb.left() - self.ds_popup.width() - 8
        if x < avail.left() + 4:
            x = gb.right() + 8
        cy = gb.top() + gb.height() / 2
        y = int(cy - self.ds_popup.height() / 2)
        y = max(avail.top() + 4, min(y, avail.bottom() - self.ds_popup.height() - 4))
        self.ds_popup.move(x, y)

    # ---------- 剪贴板 AI ----------
    def open_clipboard_popup(self):
        if self.clip_popup is None:
            self.clip_popup = ClipboardPopup(self)
        self._place_clip_popup()
        self.clip_popup.show()
        self.clip_popup.raise_()
        self.clip_popup.process()          # 打开即自动读取

    def _place_clip_popup(self):
        if not self.ds_bar:
            return
        br = self.ds_bar.button_rect("clipboard")
        gtop = self.ds_bar.frameGeometry().topLeft()
        gb = QRect(gtop + br.topLeft(), br.size())
        avail = avail_rect(self)
        x = gb.left() - self.clip_popup.width() - 8
        if x < avail.left() + 4:
            x = gb.right() + 8
        cy = gb.top() + gb.height() / 2
        y = int(cy - self.clip_popup.height() / 2)
        y = max(avail.top() + 4, min(y, avail.bottom() - self.clip_popup.height() - 4))
        self.clip_popup.move(x, y)

    def run_ai_request(self, messages, cb):
        api_key = (self.cfg.get("deepseek_api_key") or "").strip()
        if not api_key:
            cb("还没有配置 DeepSeek API Key（sk-…），请到设置里填写。", False)
            return
        self.clip_thread = AskRequestThread(api_key, messages)
        self.clip_thread.reply_ready.connect(cb)
        self.clip_thread.start()

    # ---------- 整理内存 ----------
    def start_clean(self):
        if getattr(self, "_clean_running", False):
            return
        self._clean_running = True
        self.speak_auto("clean_start")
        self.clean_worker = CleanWorker(APP_DIR)
        self.clean_worker.clean_done.connect(self._on_clean_done)
        self.clean_worker.start()

    def _on_clean_done(self, d):
        self._clean_running = False
        mb = int(d.get("freed_mb", 0))
        self.speak_manual("clean_done", mb=mb)

    # ---------- 夜间模式 ----------
    def toggle_night_mode(self):
        self.cfg["night_mode"] = not bool(self.cfg.get("night_mode"))
        save_config(self.cfg)
        _apply_palette(self.cfg["night_mode"])
        self.panel.rebuild_style()
        if self.ask_popup:
            self.ask_popup.rebuild()
        if self.clip_popup:
            self.clip_popup.rebuild()
        for w in QApplication.allWidgets():
            w.update()

    # ---------- 问爱丽丝 ----------
    def open_ask_popup(self):
        if self.ask_popup is None:
            self.ask_popup = AskPopup(self)
        self._place_ask_popup()
        self.ask_popup.show()
        self.ask_popup.raise_()
        self.ask_popup.input.setFocus()

    def _place_ask_popup(self):
        if not self.ds_bar:
            return
        br = self.ds_bar.button_rect("ask")
        gtop = self.ds_bar.frameGeometry().topLeft()
        gb = QRect(gtop + br.topLeft(), br.size())
        avail = avail_rect(self)
        x = gb.left() - self.ask_popup.width() - 8
        if x < avail.left() + 4:
            x = gb.right() + 8
        cy = gb.top() + gb.height() / 2
        y = int(cy - self.ask_popup.height() / 2)
        y = max(avail.top() + 4, min(y, avail.bottom() - self.ask_popup.height() - 4))
        self.ask_popup.move(x, y)

    def start_ask(self, messages):
        api_key = (self.cfg.get("deepseek_api_key") or "").strip()
        if not api_key or not self.ask_popup:
            return
        self.ask_thread = AskRequestThread(api_key, messages)
        self.ask_thread.reply_ready.connect(self._on_ask_reply)
        self.ask_thread.start()

    def _on_ask_reply(self, text, ok):
        if self.ask_popup:
            self.ask_popup.set_reply(text, ok)
        self.ask_thread = None

    # ---------- 卡片/入口 ----------
    def set_card_visible(self, key, visible):
        self.cfg[key] = bool(visible)
        save_config(self.cfg)
        self._relayout()

    def music_blank_click(self):
        try:
            bring_cloudmusic_front(self.music_worker._cloudmusic_pids())
        except Exception:
            pass

    def music_open_client(self):
        self.music_blank_click()

    def _on_track_meta(self, song, artist):
        """用搜索接口的权威信息纠正歌名/歌手（窗口标题顺序不固定）。"""
        if song and self.music_card.title != song:
            self.music_card.set_track(artist, song)


    def show_weather_detail(self):
        self._detail_windows["weather"] = WeatherDetail(self)
        self._detail_windows["weather"].show()

    def show_status_detail(self):
        self._detail_windows["status"] = StatusDetail(self)
        self._detail_windows["status"].show()

    def show_task_detail(self):
        td = self._detail_windows.get("task")
        if td is None:
            td = TaskDetail(self)
            self._detail_windows["task"] = td
        td._place()
        td.show()
        td.raise_()

    def show_task_recognition(self):
        dlg = self._detail_windows.get("task_recognition")
        if dlg is None:
            dlg = TaskRecognitionDialog(self)
            self._detail_windows["task_recognition"] = dlg
        dlg.refresh()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def show_settings(self):
        self._detail_windows["settings"] = SettingsDialog(self)
        self._detail_windows["settings"].show()

    def history_today(self):
        out = []
        today = time.strftime("%Y-%m-%d")
        try:
            with open(os.path.join(DATA_DIR, "history.jsonl"), "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        if str(r.get("end", "")).startswith(today):
                            out.append(r)
                    except json.JSONDecodeError:
                        pass
        except OSError:
            pass
        return out

    # ---------- 设置应用 ----------
    def apply_settings(self):
        if self.weather_worker.city != self.cfg.get("city"):
            self.weather_worker.set_location(self.cfg.get("city", ""))
        self.panel.refresh_launch()
        self.ds_worker.wake()
        self._relayout()
        self._write_autostart(bool(self.cfg.get("autostart")))

    def _write_autostart(self, enabled):
        startup = os.path.join(os.environ.get("APPDATA", ""),
                               r"Microsoft\Windows\Start Menu\Programs\Startup")
        path = os.path.join(startup, "ArisDeskPet.cmd")
        try:
            if enabled:
                pyw = sys.executable.replace("python.exe", "pythonw.exe")
                with open(path, "w", encoding="gbk", errors="ignore") as f:
                    f.write("@echo off\r\n"
                            "timeout /t 8 /nobreak >nul\r\n"
                            f'cd /d "{APP_DIR}"\r\n'
                            f'start "" "{pyw}" pet_watchdog.py\r\n')
            elif os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    # ---------- 退出 ----------
    def exit_pet(self):
        self.speak_manual("bye")
        try:
            with open(EXIT_FLAG, "w", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError:
            pass
        QTimer.singleShot(900, QApplication.instance().quit)

    def closeEvent(self, ev):
        self.stop_threads()
        self.tray.hide()
        super().closeEvent(ev)


# ---------------- 入口 ----------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true", help="5 秒自测后退出")
    ap.add_argument("--grab", action="store_true", help="输出布局预览图")
    args = ap.parse_args()

    # 高 DPI 适配：必须在 QApplication 创建之前设置
    try:
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    except Exception:
        pass
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # Per-Monitor DPI Aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(f"QWidget {{ font-family: '{FONT}'; }}")

    win = PetWindow()
    win.show()

    if args.selftest:
        def _ok():
            print("SELFTEST OK")
            app.quit()
        QTimer.singleShot(5000, _ok)
        rc = app.exec_()
        win.stop_threads()
        sys.exit(rc)

    if args.grab:
        def _snap():
            win.toggle_panel()
            QTimer.singleShot(900, _save)

        def _save():
            win.grab().save(os.path.join(APP_DIR, "layout_preview.png"))
            win.panel.grab().save(os.path.join(APP_DIR, "quick_panel_preview.png"))
            print("GRAB OK")
            app.quit()
        QTimer.singleShot(1500, _snap)
        app.exec_()
        win.stop_threads()
        sys.exit(0)

    app.aboutToQuit.connect(win.stop_threads)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
