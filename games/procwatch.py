"""監看遊戲啟動與結束。

只用 Windows API（ctypes），不需要額外套件。每次輪詢只對「新出現的程序」查路徑與偵測引擎，
已知程序只比對 PID，所以常駐時幾乎不吃 CPU；記憶體只存目前活著的程序。
"""
import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
# Windows 系統資料夾不可能是遊戲，直接跳過。Program Files 不能跳：Steam 遊戲預設裝在那裡
SKIP_PREFIXES = tuple(os.path.normcase(p) + os.sep for p in filter(None, (os.environ.get("SystemRoot"),)))

if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.K32EnumProcesses.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD))


def list_pids():
    size = 2048
    while True:
        arr = (wintypes.DWORD * size)()
        needed = wintypes.DWORD()
        if not _k32.K32EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
            raise OSError(ctypes.get_last_error(), "EnumProcesses 失敗")
        n = needed.value // ctypes.sizeof(wintypes.DWORD)
        if n < size:
            return set(arr[:n])
        size *= 2


def exe_path(pid):
    """回傳程序的完整路徑；沒權限（系統程序）或已結束回傳 None。"""
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        return buf.value if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else None
    finally:
        _k32.CloseHandle(h)


class GameWatcher:
    """
    背景執行緒輪詢程序：on_start(pid, exe, game) 在遊戲啟動時呼叫，on_exit(pid, game) 在遊戲結束時呼叫。
    find(exe) 決定這個執行檔是不是遊戲（回傳 Game 或 None）。回呼都在背景執行緒，介面要自己轉回主執行緒。
    """

    def __init__(self, find, on_start, on_exit, interval=2.0):
        self.find, self.on_start, self.on_exit, self.interval = find, on_start, on_exit, interval
        self._seen = set(list_pids())   # 啟動前就在跑的程序不算（避免把開著的程式全部掃一遍）
        self._games = {}                # pid → Game（只存遊戲）
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="GameWatcher", daemon=True)
        self._own = os.getpid()

    def start(self, scan_running=True):
        if scan_running:  # 遊戲比翻譯中心先開：也要認得
            self._seen = set()
        self._thread.start()

    def stop(self):
        self._stop.set()

    def poll(self):
        pids = list_pids()
        for pid in pids - self._seen:
            if pid == self._own:
                continue
            exe = exe_path(pid)
            if not exe or os.path.normcase(exe).startswith(SKIP_PREFIXES):
                continue
            try:
                game = self.find(exe)
            except Exception:  # 偵測出錯不能讓監看停掉
                log.exception("detect failed: %s", exe)
                continue
            if game:
                self._games[pid] = game
                self.on_start(pid, exe, game)
        for pid in [p for p in self._games if p not in pids]:
            self.on_exit(pid, self._games.pop(pid))
        self._seen = pids

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:
                log.exception("watcher poll failed")
            self._stop.wait(self.interval)
