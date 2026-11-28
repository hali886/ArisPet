"""Select this interpreter's Qt files and probe native GUI startup in a child."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time

_dll_handles = []


def prepare_qt():
    spec = importlib.util.find_spec('PyQt5')
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError('PyQt5 is not installed in: ' + sys.executable)
    package = Path(next(iter(spec.submodule_search_locations)))
    roots = [package / 'Qt5', package / 'Qt', package]
    root = next((p for p in roots if (p / 'plugins' / 'platforms').is_dir()), None)
    if root is None:
        raise RuntimeError('PyQt5 platform plugin directory is missing: ' + str(package))
    plugins = root / 'plugins'
    if os.name == 'nt' and not (plugins / 'platforms' / 'qwindows.dll').is_file():
        raise RuntimeError('Missing Windows platform plugin: ' + str(plugins / 'platforms' / 'qwindows.dll'))
    # Process-local only: never change the user's system environment variables.
    os.environ['QT_PLUGIN_PATH'] = str(plugins)
    os.environ['QT_QPA_PLATFORM_PLUGIN_PATH'] = str(plugins / 'platforms')
    os.environ.pop('QT_QPA_FONTDIR', None)
    if os.name == 'nt':
        if os.environ.get('QT_QPA_PLATFORM') not in ('offscreen', 'minimal'):
            os.environ['QT_QPA_PLATFORM'] = 'windows'
        dlls = root / 'bin'
        if dlls.is_dir():
            if hasattr(os, 'add_dll_directory'):
                _dll_handles.append(os.add_dll_directory(str(dlls)))
            os.environ['PATH'] = str(dlls) + os.pathsep + os.environ.get('PATH', '')
    from PyQt5.QtCore import QCoreApplication
    QCoreApplication.setLibraryPaths([str(plugins)])
    return str(plugins)


def check_qt_runtime(interpreter, log_path):
    """A native abort cannot kill the caller; timeout includes any blocked dialog."""
    env = os.environ.copy()
    env.update(QT_DEBUG_PLUGINS='1', QT_FORCE_STDERR_LOGGING='1',
               QT_LOGGING_TO_CONSOLE='1', PYTHONIOENCODING='utf-8')
    if os.name == 'nt':
        env['QT_QPA_PLATFORM'] = 'windows'  # Must test the actual desktop backend.
    try:
        with open(log_path, 'a', encoding='utf-8') as output:
            output.write('\n=== Qt startup check %s / %s ===\n' % (time.ctime(), interpreter))
            output.flush()
            result = subprocess.run(list(interpreter) + [str(Path(__file__).resolve()), '--probe'],
                                    cwd=str(Path(__file__).resolve().parent), env=env,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=25,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            output.write('Qt probe exit code: %s\n' % result.returncode)
            return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as error:
        try:
            with open(log_path, 'a', encoding='utf-8') as output:
                output.write('Qt probe failed: %s\n' % error)
        except OSError:
            pass
        return False


if __name__ == '__main__':
    plugins = prepare_qt()
    from PyQt5.QtWidgets import QApplication, QWidget
    app = QApplication([])
    widget = QWidget()
    widget.winId()  # Create a native window handle without showing a desktop pet.
    app.processEvents()
    print('QT_STARTUP_OK backend=%s plugins=%s' % (app.platformName(), plugins), flush=True)
    widget.close()
