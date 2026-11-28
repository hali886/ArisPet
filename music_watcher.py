# -*- coding: utf-8 -*-
"""Aris 桌宠 —— 网易云音乐联动。

曲目：读网易云客户端窗口标题（"歌手 - 歌名"）。
播放判定：WASAPI 每会话音频峰值（IAudioMeterInformation，阈值 0.02），200ms 轮询。
封面/时长：网易云搜索接口，落盘缓存于 data/covers。
控制：媒体键（上一首 / 播放暂停 / 下一首）。
"""
import ctypes
import hashlib
import json
import os
import time
from ctypes import wintypes

import psutil
import requests
from PyQt5.QtCore import QThread, pyqtSignal

user32 = ctypes.windll.user32
ole32 = ctypes.windll.ole32
kernel32 = ctypes.windll.kernel32

# ---------------- COM / WASAPI ----------------
class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort),
                ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


def _g(s):
    s = s.strip("{}").replace("-", "")
    return _GUID(int(s[:8], 16), int(s[8:12], 16), int(s[12:16], 16),
                 tuple(int(s[i:i + 2], 16) for i in range(16, 32, 2)))


CLSID_MMDeviceEnumerator = _g("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = _g("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioSessionManager2 = _g("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAudioSessionControl2 = _g("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
IID_IAudioMeterInformation = _g("C02216F6-8C67-4B5B-9D00-D008E73E0064")


def _vtbl(ptr, idx, restype, *atypes):
    """取 COM 对象 vtable 第 idx 个函数，包装成可调用对象。ptr 为 c_void_p。"""
    vtbl_addr = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    func_addr = ctypes.cast(vtbl_addr, ctypes.POINTER(ctypes.c_void_p))[idx]
    return ctypes.WINFUNCTYPE(restype, *atypes)(func_addr)


def _hr(hr):
    return hr & 0xFFFFFFFF >= 0x80000000


class AudioPeakMeter:
    """返回 {pid: peak}，网易云命中的会话统一记录在键 -1 下。"""

    def __init__(self):
        self._co_init = False
        self._watch_pids = set()
        try:
            ole32.CoInitializeEx(None, 0x2)      # COINIT_APARTMENTTHREADED
            self._co_init = True
        except Exception:
            pass

    def set_watch_pids(self, pids):
        self._watch_pids = set(pids or ())

    def _release(self, ptr):
        try:
            _vtbl(ptr, 2, ctypes.c_ulong)(ptr)
        except Exception:
            pass

    def peaks(self):
        out = {}
        if not self._co_init:
            return out
        try:
            enum_p = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, 1,
                                        ctypes.byref(IID_IMMDeviceEnumerator),
                                        ctypes.byref(enum_p))
            if _hr(hr) or not enum_p.value:
                return out
            dev_p = ctypes.c_void_p()
            _vtbl(enum_p, 4, ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                  ctypes.POINTER(ctypes.c_void_p))(enum_p, 0, 1, ctypes.byref(dev_p))
            self._release(enum_p)
            if not dev_p.value:
                return out
            mgr_p = ctypes.c_void_p()
            _vtbl(dev_p, 3, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID),
                  ctypes.c_ulong, ctypes.c_void_p,
                  ctypes.POINTER(ctypes.c_void_p))(dev_p, ctypes.byref(IID_IAudioSessionManager2),
                                                   23, None, ctypes.byref(mgr_p))
            self._release(dev_p)
            if not mgr_p.value:
                return out
            senum_p = ctypes.c_void_p()
            _vtbl(mgr_p, 5, ctypes.c_long, ctypes.c_void_p,
                  ctypes.POINTER(ctypes.c_void_p))(mgr_p, ctypes.byref(senum_p))
            self._release(mgr_p)
            if not senum_p.value:
                return out
            n = ctypes.c_uint()
            _vtbl(senum_p, 3, ctypes.c_long, ctypes.c_void_p,
                  ctypes.POINTER(ctypes.c_uint))(senum_p, ctypes.byref(n))
            for i in range(min(n.value, 40)):
                ctl_p = ctypes.c_void_p()
                _vtbl(senum_p, 4, ctypes.c_long, ctypes.c_void_p, ctypes.c_uint,
                      ctypes.POINTER(ctypes.c_void_p))(senum_p, i, ctypes.byref(ctl_p))
                if not ctl_p.value:
                    continue
                pid, ident = self._session_identity(ctl_p)
                peak = self._session_peak(ctl_p)
                if peak is not None:
                    if pid and "cloudmusic" not in ident.lower():
                        out[pid] = peak
                    elif "cloudmusic" in ident.lower() or pid in self._watch_pids:
                        # pid 匹配，或标识串映像路径命中网易云
                        out[-1] = max(out.get(-1, 0.0), peak)
                self._release(ctl_p)
            self._release(senum_p)
        except Exception:
            pass
        return out

    def _session_identity(self, ctl_p):
        """返回 (pid, image_path)。

        兼容两种 vtable 布局：标准系统 idx12=GetProcessId(DWORD*)，只写 4 字节；
        部分新系统（如 Win11 26200）idx12=GetSessionIdentifier(LPWSTR)，写 8 字节
        指针，其字符串形如 "{...}.{guid}|\\Device\\...\\cloudmusic.exe"，含映像路径。
        """
        c2 = ctypes.c_void_p()
        _vtbl(ctl_p, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID),
              ctypes.POINTER(ctypes.c_void_p))(ctl_p, ctypes.byref(IID_IAudioSessionControl2),
                                               ctypes.byref(c2))
        if not c2.value:
            return 0, ""
        pid, ident = 0, ""
        buf = (ctypes.c_ubyte * 16)()
        try:
            fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_ubyte * 16))(
                ctypes.cast(ctypes.cast(c2, ctypes.POINTER(ctypes.c_void_p)).contents.value,
                            ctypes.POINTER(ctypes.c_void_p))[12])
            hr = fn(c2, ctypes.byref(buf))
            if hr == 0:
                b = bytes(buf)
                if b[4:8] == b"\x00\x00\x00\x00":
                    pid = int.from_bytes(b[:4], "little")
                else:
                    ptr = int.from_bytes(b[:8], "little")
                    try:
                        ident = ctypes.wstring_at(ptr, 260)
                    except Exception:
                        ident = ""
                    ole32.CoTaskMemFree(ctypes.c_void_p(ptr))
        except Exception:
            pass
        self._release(c2)
        return pid, ident

    def _session_peak(self, ctl_p):
        m = ctypes.c_void_p()
        _vtbl(ctl_p, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID),
              ctypes.POINTER(ctypes.c_void_p))(ctl_p, ctypes.byref(IID_IAudioMeterInformation),
                                               ctypes.byref(m))
        if not m.value:
            return None
        v = ctypes.c_float()
        _vtbl(m, 3, ctypes.c_long, ctypes.c_void_p,
              ctypes.POINTER(ctypes.c_float))(m, ctypes.byref(v))
        self._release(m)
        return v.value


# ---------------- 窗口标题 ----------------
def _window_titles_by_pid(pid_names):
    """枚举可见窗口，返回 [(pid, title)]，只保留目标进程。"""
    hits = []

    def _cb(h, _l):
        try:
            if not user32.IsWindowVisible(h):
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pid_names:
                buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(h, buf, 512)
                t = buf.value.strip()
                if t:
                    hits.append((pid.value, h, t))
        except Exception:
            pass
        return True

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return hits


def send_media_key(vk):
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, 2, 0)      # KEYEVENTF_KEYUP


VK_MEDIA_PREV = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_MEDIA_NEXT = 0xB0


def bring_cloudmusic_front(pid_names):
    hits = _window_titles_by_pid(pid_names)
    if not hits:
        return False
    pid, hwnd, _t = hits[0]
    try:
        user32.ShowWindow(hwnd, 9)       # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ---------------- 工作线程 ----------------
class MusicWorker(QThread):
    track_changed = pyqtSignal(str, str)     # artist, song
    playing_changed = pyqtSignal(bool)
    progress_changed = pyqtSignal(float, int)  # elapsed_ms, duration_ms
    cover_ready = pyqtSignal(str, int)       # cover_path, duration_ms
    track_meta = pyqtSignal(str, str)        # 纠正后的 (歌名, 歌手)

    def __init__(self, data_dir):
        super().__init__()
        self.data_dir = data_dir
        self.cover_dir = os.path.join(data_dir, "covers")
        self._stop = False
        self.duration_ms = 0
        self.elapsed = 0.0
        self.playing = False
        self._cur_title = None
        self._first_sound = True
        self._cover_cache = {}               # title -> (path, duration)
        os.makedirs(self.cover_dir, exist_ok=True)

    def stop(self):
        self._stop = True

    def run(self):
        meter = AudioPeakMeter()
        pid_names = {}
        names_ts = 0.0
        last = time.time()
        while not self._stop:
            now = time.time()
            dt = now - last
            last = now
            time.sleep(0.2)
            if now - names_ts > 5:
                names_ts = now
                pid_names = self._cloudmusic_pids()
            if not pid_names:
                # 客户端退出：清空曲目与播放态
                if self.playing:
                    self.playing = False
                    self.playing_changed.emit(False)
                if self._cur_title:
                    self._cur_title = None
                    self.track_changed.emit("", "")
                continue
            hits = _window_titles_by_pid(pid_names)
            # 只认「歌名 - 歌手」标题；窗口缩到托盘拿不到标题时沿用上一首
            title = next((t for _pid, _h, t in hits if " - " in t), "")
            if title and title != self._cur_title:
                self._cur_title = title
                self._first_sound = True
                self.elapsed = 0.0
                artist, song = self._parse(title)
                self.track_changed.emit(artist, song)
                self._fetch_cover(artist, song)
            meter.set_watch_pids(pid_names)
            peaks = meter.peaks()
            peak = peaks.get(-1, 0.0)
            for p in pid_names:
                peak = max(peak, peaks.get(p, 0.0))
            is_playing = peak > 0.02 and bool(self._cur_title)
            if title != self._cur_title:
                self._cur_title = title
                self._first_sound = True
                self.elapsed = 0.0
                artist, song = self._parse(title)
                self.track_changed.emit(artist, song)
                self._fetch_cover(artist, song)
            if is_playing and self._first_sound:
                # 换歌后等“首次出声”再归零进度，抵消缓冲造成的偏快
                self._first_sound = False
                self.elapsed = 0.0
            if is_playing:
                self.elapsed += dt
            if is_playing != self.playing:
                self.playing = is_playing
                self.playing_changed.emit(is_playing)
            self.progress_changed.emit(int(self.elapsed * 1000), self.duration_ms or 0)

    @staticmethod
    def _cloudmusic_pids():
        out = set()
        for p in psutil.process_iter(["pid", "name"]):
            try:
                n = (p.info["name"] or "").lower()
                if "cloudmusic" in n:
                    out.add(p.info["pid"])
            except Exception:
                pass
        return out

    @staticmethod
    def _parse(title):
        # 网易云 3.x 窗口标题为「歌名 - 歌手」
        if " - " in title:
            song, artist = title.split(" - ", 1)
            return artist.strip(), song.strip()
        return "", title.strip()

    # ---------- 封面 ----------
    def _fetch_cover(self, artist, song):
        if not song:
            self.duration_ms = 0
            return
        key = f"{artist} - {song}"
        if key in self._cover_cache:
            path, dur, meta = self._cover_cache[key]
            self.duration_ms = dur
            self.cover_ready.emit(path, dur)
            if meta:
                self.track_meta.emit(meta[1], meta[0])
            return
        dur = 0
        path = ""
        meta = None
        try:
            r = requests.get(
                "https://music.163.com/api/search/get/web",
                params={"s": f"{artist} {song}".strip(), "type": 1, "limit": 1, "offset": 0},
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com"},
                timeout=6,
            ).json()
            songs = (r.get("result") or {}).get("songs") or []
            if songs:
                dur = int(songs[0].get("duration") or 0)
                sid = songs[0].get("id")
                s_name = (songs[0].get("name") or "").strip()
                s_artist = ""
                for ar in (songs[0].get("artists") or []):
                    if ar.get("name"):
                        s_artist = ar["name"].strip()
                        break
                # 网易云窗口标题的“歌名/歌手”顺序不固定；
                # 用搜索结果的权威信息纠正显示（须与标题能对上，防搜错串台）
                t_low = key.lower()
                if s_name and s_name.lower() in t_low:
                    meta = (s_name, s_artist)
                elif s_artist and s_artist.lower() in t_low:
                    meta = (s_artist, s_name)
                pic = ""
                if sid:
                    try:
                        r2 = requests.get(
                            "https://music.163.com/api/song/detail/",
                            params={"id": sid, "ids": f"[{sid}]"},
                            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com"},
                            timeout=6,
                        ).json()
                        dlist = r2.get("songs") or []
                        if dlist:
                            pic = (dlist[0].get("album") or {}).get("picUrl") or ""
                    except Exception:
                        pic = ""
                if pic:
                    h = hashlib.md5(key.encode("utf-8")).hexdigest()[:16]
                    path = os.path.join(self.cover_dir, h + ".jpg")
                    if not os.path.isfile(path):
                        img = requests.get(pic, timeout=8).content
                        with open(path, "wb") as f:
                            f.write(img)
        except Exception:
            path, dur, meta = "", 0, None
        self._cover_cache[key] = (path, dur, meta)
        self.duration_ms = dur
        self.cover_ready.emit(path, dur)
        if meta:
            self.track_meta.emit(meta[1], meta[0])
