# -*- coding: utf-8 -*-
"""Aris 桌宠 · 启动引导（带可见窗口）。

职责：
1. 校验运行环境（是否完整解压、Python 版本是否够）
2. 检查依赖（PyQt5 / psutil / requests），缺失时安装并实时显示进度
3. 启动守护进程，并**确认桌宠真正跑起来**后再给出结论
4. 全程写入 bootstrap.log，便于排查

用法：由 start_pet.bat 调用；加 --dry-run 只检查不启动。
"""
import ctypes
import os
import subprocess
import sys
import time
import traceback
from qt_runtime import check_qt_runtime

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(APP_DIR, "bootstrap.log")
DEPS = ("PyQt5", "psutil", "requests")
CHECK_CODE = "import PyQt5, psutil, requests"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
STILL_ACTIVE = 259
MUTEX_NAME = "ArisDeskPet_SingleInstance"
SYNCHRONIZE = 0x00100000
HOLD_OK = 6          # 成功时窗口停留秒数
WAIT_PET = 15        # 等待桌宠出现的秒数


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def redirect_stderr():
    """把标准错误也写入 bootstrap.log，任何未预期异常都不会丢失。"""
    try:
        f = open(LOG_PATH, "a", encoding="utf-8", errors="replace")
        sys.stderr = f
    except Exception:
        pass


def setup_output():
    """控制台编码兜底（Windows 控制台按本地代码页输出中文）。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def pause(msg="按回车键退出…"):
    """等待用户确认；无 stdin 时也停留几秒，避免窗口瞬间消失。"""
    try:
        print("")
        input(msg)
    except Exception:
        time.sleep(5)


def bar(char="-", n=56):
    print(char * n)


def deps_ok():
    try:
        r = subprocess.run([sys.executable, "-c", CHECK_CODE],
                           capture_output=True, timeout=90, creationflags=NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False


def repair_qt():
    """Reinstall into a project-local venv; leave other Python apps untouched."""
    directory = os.path.join(APP_DIR, '.venv')
    python = os.path.join(directory, 'Scripts', 'python.exe')
    env = os.environ.copy()
    for key in ('PYTHONHOME', 'PYTHONPATH', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'):
        env.pop(key, None)
    print('正在为桌宠准备独立环境 .venv，不修改其他软件的 Python 依赖。')
    if not os.path.isfile(python):
        if os.path.exists(directory):
            print('.venv 不完整，请将本文件夹内的 .venv 改名后再运行修复。')
            return False
        if subprocess.call([sys.executable, '-m', 'venv', directory], env=env):
            return False
    for source in (["-i", MIRROR], []):
        command = [python, '-m', 'pip', 'install', '--disable-pip-version-check',
                   '--upgrade', '--force-reinstall', '--no-cache-dir'] + source + list(DEPS)
        if subprocess.call(command, env=env) == 0:
            if check_qt_runtime([python], os.path.join(APP_DIR, 'qt_startup.log')):
                print('修复与 Windows 图形自检通过。请双击 start_pet.bat 启动。')
                return True
            break
    print('修复未通过，请把 qt_startup.log 和 bootstrap.log 发给开发者。')
    print('如果日志提示缺少 DLL，还需排查系统运行库或安全软件隔离记录。')
    return False


def install_deps(dry_run=False):
    print("开始安装依赖（首次约需 1-3 分钟，请勿关闭本窗口）…")
    bar()
    log("开始安装依赖")
    attempts = [
        ("国内镜像", [sys.executable, "-m", "pip", "install",
                      "--disable-pip-version-check", "-i", MIRROR] + list(DEPS)),
        ("默认源", [sys.executable, "-m", "pip", "install",
                    "--disable-pip-version-check"] + list(DEPS)),
    ]
    for i, (label, cmd) in enumerate(attempts):
        if dry_run:
            print("[dry-run] 将执行:", " ".join(cmd[:6]), "…", label)
            continue
        print(">>> 使用%s安装…" % label)
        log("pip install via " + label)
        try:
            rc = subprocess.call(cmd)
        except Exception as e:
            print("调用 pip 失败:", e)
            log("pip 调用失败: %s" % e)
            rc = 1
        if rc == 0 and deps_ok():
            log("依赖安装成功（%s）" % label)
            return True
        log("该源安装失败 rc=%s（%s）" % (rc, label))
        if i + 1 < len(attempts):
            print("该源安装失败，换下一个源重试…")
    return False


def pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        ec = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(ec))
        k.CloseHandle(h)
        return bool(ok) and ec.value == STILL_ACTIVE
    except Exception:
        return False


def pet_running():
    """桌宠是否在运行：用命名互斥体判断（不受 PID 复用影响）。"""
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


def pet_window_visible():
    """桌宠立绘窗口是否真的出现（按窗口标题查找）。"""
    try:
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        return bool(u.FindWindowW(None, "Aris 桌宠"))
    except Exception:
        return False


def wait_window(timeout=12):
    """等待立绘窗口出现（Qt 初始化需要一点时间）。"""
    end = time.time() + timeout
    while time.time() < end:
        if pet_window_visible():
            return True
        time.sleep(0.5)
    return False


def read_pet_pid():
    try:
        with open(os.path.join(APP_DIR, "data", "pet.pid"), "r", encoding="utf-8") as f:
            return int((f.read() or "0").strip() or 0)
    except Exception:
        return 0


def launch():
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    flags = 0x00000008          # DETACHED_PROCESS
    if pyw.lower().endswith("python.exe"):
        flags |= NO_WINDOW
    subprocess.Popen([pyw, os.path.join(APP_DIR, "pet_watchdog.py")],
                     cwd=APP_DIR, creationflags=flags, close_fds=True)
    log("已启动 pet_watchdog.py（解释器 %s）" % pyw)


def confirm_started():
    """等待桌宠真正运行；返回 (pid, 是否本来就在运行)。

    以命名互斥体为准（准确反映"是否有桌宠实例在跑"），PID 仅作参考展示。
    """
    if pet_running():
        return read_pet_pid(), True
    end = time.time() + WAIT_PET
    while time.time() < end:
        if pet_running():
            return read_pet_pid(), False
        time.sleep(0.5)
    return 0, False


def show_log_tail(name, lines=6):
    """把关键日志末尾几行显示出来，便于定位问题。"""
    path = os.path.join(APP_DIR, name)
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            tail = f.read().strip().splitlines()[-lines:]
    except Exception:
        return
    if not tail:
        return
    bar()
    print("【%s 末尾内容】" % name)
    for line in tail:
        print("  " + line[:110])


def main():
    dry_run = "--dry-run" in sys.argv
    local_python = os.path.join(APP_DIR, '.venv', 'Scripts', 'python.exe')
    if ("--repair-qt" not in sys.argv and os.path.isfile(local_python)
            and os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(local_python)):
        env = os.environ.copy()
        env.pop('PYTHONHOME', None)
        env.pop('PYTHONPATH', None)
        return subprocess.call([local_python, os.path.abspath(__file__)] + sys.argv[1:], env=env)
    redirect_stderr()
    setup_output()
    print("")
    print("   Aris 桌宠 · 启动引导")
    bar("=")
    log("bootstrap 启动 (dry_run=%s)" % dry_run)

    log("参数=%s 工作目录=%s" % (sys.argv[1:], APP_DIR))
    if '--repair-qt' in sys.argv:
        if dry_run:
            print('[dry-run] 将在 .venv 内重新安装依赖并验证 Windows 图形插件，不执行修改。')
            return 0
        return 0 if repair_qt() else 1
    if not os.path.isfile(os.path.join(APP_DIR, "main.py")):
        print("没有找到程序文件 main.py。")
        print("请先把压缩包【完整解压】到一个文件夹，再双击 start_pet.bat。")
        log("缺少 main.py（可能未解压）")
        pause()
        return 1

    print("Python :", sys.executable)
    print("版本   :", sys.version.split()[0])
    if sys.version_info < (3, 8):
        print("版本过低：本程序需要 Python 3.8 或更高版本。")
        log("Python 版本过低")
        pause()
        return 1

    if deps_ok():
        print("依赖   : 已就绪 ✓")
        log("依赖已就绪")
    else:
        print("依赖   : 缺少 PyQt5 / psutil / requests")
        bar()
        if not install_deps(dry_run):
            print("")
            print("依赖安装失败 ✗")
            print("可在命令行里手动执行下面这行，再重新运行 start_pet.bat：")
            print("    pip install PyQt5 psutil requests")
            pause()
            return 1
        print("依赖安装完成 ✓")
    bar()

    print('正在检查 Windows 图形插件…')
    if not check_qt_runtime([sys.executable], os.path.join(APP_DIR, 'qt_startup.log')):
        print('图形环境检查失败，已停止启动，避免反复弹出 Qt 错误。')
        print('请双击 repair_qt.bat 修复桌宠独立运行环境。')
        print('详细原因见 qt_startup.log；仅重新安装桌宠文件可能无法解决。')
        log('Qt native startup check failed')
        if not dry_run:
            pause()
        return 1
    if dry_run:
        print("[dry-run] 检查通过，将启动 pet_watchdog.py")
        return 0

    print("正在启动桌宠…")
    try:
        launch()
    except Exception as e:
        print("启动失败:", e)
        log("launch 异常: %s" % e)
        pause()
        return 1

    pid, already = confirm_started()
    bar()
    if already:
        print("检测到桌宠已经在运行了，本次无需重复启动。")
        print("请查看屏幕右下角或系统托盘；如果看不到立绘，可能是窗口被移到了屏幕外，")
        print("可在托盘右键 → 退出，然后重新运行本程序。")
        log("桌宠已在运行（互斥体存在）pid=%s" % pid)
    elif pid:
        print("桌宠启动成功 ✓ (pid %d)" % pid)
        log("桌宠启动成功 pid=%d" % pid)
        if not wait_window(12):
            print("")
            print("提示：进程在运行，但暂时没找到立绘窗口。常见原因：")
            print("  · 当前有全屏程序（浏览器 F11 / 游戏 / 视频全屏）——")
            print("    桌宠为避免打扰会自动隐身，退出全屏后就会重新出现；")
            print("  · 也可以点任务栏右下角的系统托盘图标确认它是否在运行。")
    else:
        print("桌宠没有成功启动 ✗")
        print("可能原因：依赖未装好 / 解释器不兼容 / 被杀毒软件拦截。")
        show_log_tail("watchdog.log")
        show_log_tail("pet_error.log")
        print("")
        print("可以把上面这些信息发给开发者，或查看同目录的 bootstrap.log。")
        log("确认桌宠未启动")
        pause()
        return 1

    print("立绘应该在屏幕右下角（可拖动）；若看不到，可点系统托盘图标确认。")
    print("本窗口 %d 秒后自动关闭，也可以直接关闭。" % HOLD_OK)
    time.sleep(HOLD_OK)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("\n启动引导发生异常：")
        traceback.print_exc()
        log("未捕获异常:\n" + traceback.format_exc())
        pause()
        sys.exit(1)
