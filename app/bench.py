"""Optional 4312 mirror. Only a user-requested session calls prepare()."""
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time

import desktop_link


ROOT = Path(__file__).resolve().parent.parent/'local'/'mini-workbench'
SCRIPT = ROOT / 'server.cjs'
ENDPOINT = ('127.0.0.1', 4312)


def idle_status(s):
    """Recognize the complete idle response from vision/stream.cjs."""
    return (
        type(s) is dict
        and set(s) == {'source', 'fresh', 'fps', 'count', 'rec', 'encoding', 'message', 'version'}
        and s['source'] == 'idle' and s['fresh'] is False and s['encoding'] is False
        and s['rec'] is None and type(s['count']) is int and s['count'] == 0
        and type(s['fps']) in (int, float) and s['fps'] == 0
        and type(s['message']) is str and type(s['version']) is int and s['version'] >= 0
    )


def _free():
    # vision_status() also returns None on malformed HTTP or a timeout.
    # Don't launch a second workbench on a port occupied by another program.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(ENDPOINT)
        return True
    except OSError:
        return False


def _node():
    runtime = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
    if runtime.is_file():
        return str(runtime)
    node = shutil.which('node.exe')
    if node and Path(node).is_absolute() and Path(node).parent != Path.cwd():
        return node
    return None


class Mirror:
    """One instance per session. Call close() after desktop_link.Session exits."""
    def __init__(self):
        self.note = '未启用同步'
        self.owned = False
        self._child = None
        self._lock = threading.Lock()
        self._closed = threading.Event()

    def _stop_child(self):
        child = self._child
        if child is None:
            return
        try:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self.note = '请检查临时工作台是否已退出'
            return
        self._child = None
        self.owned = False

    def close(self):
        self._closed.set()
        with self._lock:
            self._stop_child()

    def prepare(self):
        with self._lock:
            if self._closed.is_set():
                return False
            try:
                status = desktop_link.vision_status()
                if status is not None:
                    if idle_status(status):
                        self.note = '临时工作台就绪' if self.owned else '工作台就绪'
                        return not self._closed.is_set()
                    self.note = '工作台忙或版本不符，仅本页取景'
                    return False
                if self._closed.is_set() or self._child is not None or not _free():
                    self.note = '4312 不可用，仅本页取景'
                    return False
                node = _node()
                if not node or not SCRIPT.is_file():
                    self.note = '未找到本机工作台或 Node，仅本页取景'
                    return False
                self.note = '正在准备临时工作台'
                self._child = subprocess.Popen(
                    [node, str(SCRIPT), '--offline'], cwd=str(ROOT),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.owned = True
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not self._closed.wait(.18):
                    if self._child.poll() is not None:
                        break
                    status = desktop_link.vision_status()
                    if status is None:
                        continue
                    if idle_status(status) and self._child.poll() is None and not self._closed.is_set():
                        self.note = '临时工作台就绪'
                        return True
                    break
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
            self.note = '工作台启动失败，仅本页取景'
            self._stop_child()
            return False
