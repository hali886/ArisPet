# -*- coding: utf-8 -*-
"""Aris 桌宠 —— 守护进程。

桌宠意外退出时自动拉起；连续快速失败时逐步退避（3s→30s）。
桌宠主动退出会写 data/normal_exit.flag，守护看到后不再重启并清理标记。
启动时会自动寻找带依赖（PyQt5/psutil/requests）的 Python 解释器；
一个都没有时，自动 pip 安装依赖后继续。仅用标准库实现。
"""
import ctypes
import os
import subprocess
import sys
import time
import traceback
from qt_runtime import check_qt_runtime

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(APP_DIR, "data")
PID_PATH = os.path.join(DATA_DIR, "pet.pid")
EXIT_FLAG = os.path.join(DATA_DIR, "normal_exit.flag")
LOCK_PATH = os.path.join(DATA_DIR, "watchdog.lock")
LOG_PATH = os.path.join(APP_DIR, "watchdog.log")

CREATE_NO_WINDOW = 0x08000000
STILL_ACTIVE = 259
MUTEX_NAME = "ArisDeskPet_SingleInstance"
SYNCHRONIZE = 0x00100000
EXIT_FLAG_TTL = 120        # 退出标记的有效期（秒）；超时视为残留并清理

# 额外的候选解释器路径（可选，例如便携环境的绝对路径）
EXTRA_CANDIDATES = []


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except OSError:
        pass


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)     # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    ec = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(ec))
    k.CloseHandle(h)
    return bool(ok) and ec.value == STILL_ACTIVE


def pet_running():
    """桌宠是否在运行：以命名互斥体为准（避免 PID 复用导致的误判）。"""
    try:
        k = ctypes.windll.kernel32
        k.OpenMutexW.restype = ctypes.c_void_p
        k.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        h = k.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
        if h:
            k.CloseHandle(ctypes.c_void_p(h))
            return True
    except Exception:
        pass
    return False


def flag_age():
    """退出标记写入至今的秒数；文件不存在返回 None。"""
    try:
        return max(0.0, time.time() - os.stat(EXIT_FLAG).st_mtime)
    except OSError:
        return None


def clear_exit_flag(attempts=4):
    """删除退出标记（带重试，应对杀软/索引服务短暂占用）。"""
    for i in range(attempts):
        try:
            os.remove(EXIT_FLAG)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.4)
    return False


def describe_rc(rc):
    """把常见 Windows 返回码翻译成人话。"""
    table = {
        3221225781: "（缺少 DLL / 运行库，例如 VC++ 运行库）",
        3221225785: "（DLL 初始化失败）",
        3221225477: "（访问越界，程序崩溃）",
        3221225725: "（栈溢出）",
        1: "（Python 异常退出）",
        -1073741819: "（内存访问错误）",
        -1073741515: "（缺少 DLL）",
    }
    try:
        return table.get(int(rc), "")
    except Exception:
        return ""


def tail_file(name, lines=10):
    """读取同目录下某个日志文件的末尾若干行（用于汇总诊断信息）。"""
    path = os.path.join(APP_DIR, name)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.read().strip().splitlines()
        return chr(10).join("    " + x[:160] for x in data[-lines:])
    except Exception:
        return ""


def read_pid():
    try:
        with open(PID_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _run_ok(cmd_list):
    try:
        r = subprocess.run(cmd_list + ["-c", "print(1)"], capture_output=True,
                           timeout=20, creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def _has_deps(cmd_list):
    try:
        r = subprocess.run(cmd_list + ["-c", "import PyQt5, psutil, requests"],
                           capture_output=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def _python_candidates():
    """列出可运行的 Python：本解释器、同目录兄弟、PATH 上的、py 启动器。"""
    exe = sys.executable
    cands = [[os.path.join(APP_DIR, '.venv', 'Scripts', 'pythonw.exe')], [exe],
             [os.path.join(os.path.dirname(exe), "pythonw.exe")],
             ["pythonw.exe"], ["python.exe"], ["py", "-3"]]
    cands += [[p] for p in EXTRA_CANDIDATES if p]
    out, seen = [], set()
    for c in cands:
        key = " ".join(c)
        if key in seen or not c[0]:
            continue
        seen.add(key)
        # 跳过 Microsoft Store 的占位程序
        if any("windowsapps" in a.lower() for a in c):
            continue
        if _run_ok(c):
            out.append(c)
    return out


def resolve_interp():
    """返回 (解释器命令列表, 依赖是否齐备)。缺失时自动 pip 安装一次。"""
    pys = _python_candidates()
    for c in pys:
        if _has_deps(c):
            return c, True
    for c in pys:
        log("依赖缺失，尝试 pip 安装: " + " ".join(c))
        try:
            subprocess.run(c + ["-m", "pip", "install", "--quiet",
                                "PyQt5", "psutil", "requests"],
                           timeout=900, creationflags=CREATE_NO_WINDOW)
        except Exception:
            continue
        if _has_deps(c):
            log("依赖安装完成: " + " ".join(c))
            return c, True
    return (pys[0] if pys else [sys.executable]), False


def _warn_once(msg):
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, "Aris 桌宠", 64)
    except Exception:
        pass


_run_log = None


def spawn(interp_list):
    """启动桌宠，并把它的输出完整写入 pet_run.log（便于诊断启动期崩溃）。"""
    global _run_log
    try:
        if _run_log is not None:
            try:
                _run_log.close()
            except Exception:
                pass
        _run_log = open(os.path.join(APP_DIR, "pet_run.log"), "a",
                        encoding="utf-8", errors="replace")
        _run_log.write("\n===== %s 启动桌宠: %s =====\n"
                       % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(interp_list)))
        _run_log.flush()
        out = _run_log
    except Exception:
        out = subprocess.DEVNULL
    cmd = interp_list + ["-u", os.path.join(APP_DIR, "main.py")]
    return subprocess.Popen(cmd, cwd=APP_DIR, creationflags=CREATE_NO_WINDOW,
                            stdin=subprocess.DEVNULL,
                            stdout=out, stderr=subprocess.STDOUT)


def main():
    try:
        return _main()
    except Exception:
        log("watchdog 启动/运行异常:\n" + traceback.format_exc())
        # 兜底：把异常也显示给用户，避免"双击后毫无动静"
        try:
            ctypes.windll.user32.MessageBoxW(
                0, "Aris 桌宠守护进程启动失败：\n\n" + traceback.format_exc()[-800:],
                "Aris 桌宠", 16)
        except Exception:
            pass
        return


def _main():
    os.makedirs(DATA_DIR, exist_ok=True)
    # 单实例保护：已 record PID 的守护还活着就不开第二只
    try:
        with open(LOCK_PATH, "r", encoding="utf-8") as f:
            old = f.read().strip()
        if old and pid_alive(old):
            log(f"已有守护进程 pid={old} 在运行，本次退出")
            return
    except OSError:
        pass
    with open(LOCK_PATH, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    log(f"watchdog 启动 pid={os.getpid()}")
    _age = flag_age()
    if _age is not None and _age > EXIT_FLAG_TTL:
        log("清理上次残留的退出标记（%.0f 秒前）" % _age)
        clear_exit_flag()
    interp, deps_ok = resolve_interp()
    log("使用解释器: " + " ".join(interp) + ("" if deps_ok else "（依赖不齐！）"))
    if not deps_ok:
        _warn_once("未找到依赖齐备的 Python 环境，桌宠可能无法启动。\n\n"
                   "请先安装 Python 3.8+，然后在本程序目录执行：\n"
                   "    pip install PyQt5 psutil requests\n\n"
                   "请运行 repair_qt.bat 修复后重新启动。")
        return
    if not check_qt_runtime(interp, os.path.join(APP_DIR, 'qt_startup.log')):
        log('Qt 图形自检失败，停止守护，避免反复弹窗')
        _warn_once('Windows 图形插件未能启动。\n请运行 repair_qt.bat 修复。\n详细信息见 qt_startup.log。')
        return
    fails = 0
    while True:
        try:
            age = flag_age()
            if age is not None:
                if age <= EXIT_FLAG_TTL:
                    # 新鲜的标记 = 用户刚点了"退出"，守护如实结束
                    log("检测到正常退出标记（%.0f 秒前），守护进程结束" % age)
                    if not clear_exit_flag():
                        log("警告：退出标记删除失败，下次启动将按过期标记处理")
                    break
                # 过期残留（多为上次删除失败）：清理后继续守护，避免永久卡死
                log("发现过期退出标记（%.0f 秒前），已清理并继续守护" % age)
                clear_exit_flag()
            if pet_running():
                time.sleep(3)
                continue
            delay = min(30, 3 * (fails + 1)) if fails else 0
            if delay:
                log(f"连续快速失败 {fails} 次，{delay}s 后重试")
                time.sleep(delay)
            fails += 1
            p = spawn(interp)
            log(f"拉起桌宠 pid={p.pid}（第 {fails} 次）")
            time.sleep(6)
            rc = p.poll()
            if rc is not None:
                # 进程已退出：把返回码和它的输出摘要记入守护日志，便于定位
                log("桌宠进程已退出，返回码=%s%s" % (rc, describe_rc(rc)))
                tail = tail_file("pet_run.log", 12)
                if tail:
                    log("pet_run.log 末尾:\n" + tail)
                try:
                    if _run_log is not None:
                        _run_log.close()
                except Exception:
                    pass
            if flag_age() is None and pet_running():
                fails = 0          # 稳定运行，重置退避
        except Exception:
            log("watchdog 异常:\n" + traceback.format_exc())
            time.sleep(5)


if __name__ == "__main__":
    main()
