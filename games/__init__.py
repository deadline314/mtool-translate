"""遊戲偵測與自動掛載翻譯。

find_game(執行檔路徑) → Game 或 None。每種引擎一個 Adapter（見 base.py），ADAPTERS 依序比對，越具體的放越前面。
"""
import os

from .base import NEEDS_RESTART, NOT_INSTALLED, READY, UNSUPPORTED, Adapter, Game, InstallError
from .clickteam import ClickteamAdapter
from .godot import GodotAdapter
from .others import OTHER_ADAPTERS
from .pgmmv import PgmmvAdapter
from .rgss import RgssAdapter
from .rpgmaker import RPGMakerAdapter
from .tyrano import TyranoAdapter
from .unity import UnityAdapter
from .unreal import UnrealAdapter
from .wolf import WolfAdapter

ADAPTERS = [UnityAdapter(), RPGMakerAdapter(), WolfAdapter(), ClickteamAdapter(), TyranoAdapter(), PgmmvAdapter(),
            RgssAdapter(), GodotAdapter(), UnrealAdapter(), *OTHER_ADAPTERS]
UNKNOWN = Adapter()
UNKNOWN.id, UNKNOWN.name, UNKNOWN.supported = "unknown", "認不出的引擎", False
UNKNOWN.hint = "認不出這款遊戲的引擎。可以試試 MTool，或用 LunaTranslator 的畫面辨識（OCR）"

MAX_PARENT_LEVELS = 3  # Unreal 的執行檔在 <遊戲>\<專案>\Binaries\Win64，要往上三層才到遊戲資料夾


def _norm(p):
    return os.path.normcase(os.path.abspath(p))


def _inside(path, folder):
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def _candidates(exe_dir, game_dir_root):
    """從執行檔所在資料夾往上找；在遊戲資料夾裡時不超出它，否則最多往上三層。"""
    folder = exe_dir
    for _ in range(MAX_PARENT_LEVELS + 1):
        yield folder
        parent = os.path.dirname(folder)
        if parent == folder or (game_dir_root and _norm(folder) == _norm(game_dir_root)):
            return
        folder = parent


def _game_dir_of(exe, game_dirs):
    """回傳執行檔所在的「遊戲資料夾裡的那款遊戲」資料夾（game_dirs 下一層），不在任何遊戲資料夾裡回傳 None。"""
    for d in game_dirs:
        if d and _inside(exe, d):  # 比對用小寫，回傳保留原本大小寫（要顯示給使用者看）
            rel = os.path.relpath(os.path.abspath(exe), os.path.abspath(d)).split(os.sep)
            return os.path.join(d, rel[0]) if len(rel) > 1 else d
    return None


def find_game(exe, game_dirs=()):
    """
    exe：執行中程式的完整路徑。game_dirs：使用者設定的遊戲資料夾。
    在遊戲資料夾裡卻認不出引擎時回傳 UNKNOWN 的 Game（讓使用者知道不能翻）；其他認不出的程式回傳 None。
    """
    in_game_dir = _game_dir_of(exe, game_dirs)
    exe_dir = os.path.dirname(exe)
    for folder in _candidates(exe_dir, in_game_dir):
        for adapter in ADAPTERS:
            if adapter.weak and not in_game_dir:
                continue
            info = adapter.detect(folder)
            if info is not None:
                return Game(folder, adapter, info)
    if in_game_dir:  # 執行檔直接放在遊戲資料夾最上層時，用執行檔所在資料夾
        top = any(_norm(in_game_dir) == _norm(d) for d in game_dirs if d)
        return Game(exe_dir if top else in_game_dir, UNKNOWN)
    return None


def status_of(game):
    """回傳 (狀態, 說明)。"""
    reason = game.adapter.unsupported_reason(game)
    if reason:
        return UNSUPPORTED, reason
    if game.adapter.is_installed(game):
        return READY, "翻譯已就緒"
    return NOT_INSTALLED, "還沒安裝翻譯"


__all__ = ["ADAPTERS", "UNKNOWN", "Adapter", "Game", "InstallError", "find_game", "status_of",
           "READY", "NEEDS_RESTART", "NOT_INSTALLED", "UNSUPPORTED"]
