"""只偵測、不能自動翻譯的引擎：認出來之後告訴使用者原因與替代方案。

之後要支援其中某個引擎，把它改寫成完整的 Adapter（實作 is_installed / install）並把 supported 改成 True。
"""
import os
import struct

from .base import Adapter, exists, listdir

MTOOL_HINT = "用 MTool 開遊戲 →「導出原文」→ 拖進 MTool翻譯器 翻譯 →「加載翻譯文件」"
OCR_HINT = "改用 LunaTranslator 的畫面辨識（OCR），浮動視窗顯示譯文"


def _has_ext(folder, *exts):
    return any(n.lower().endswith(exts) for n in listdir(folder))


def _godot_embedded(folder):
    """Godot 可以把資料包塞在 exe 最後面：檔尾是 [大小][GDPC]。"""
    for n in listdir(folder):
        if not n.lower().endswith(".exe"):
            continue
        try:
            with open(os.path.join(folder, n), "rb") as f:
                f.seek(-4, os.SEEK_END)
                if f.read(4) == b"GDPC":
                    return True
        except OSError:
            continue
    return False


class _Simple(Adapter):
    supported = False

    def __init__(self, id, name, hint, test, weak=False):
        # weak：特徵太常見（例如 nw.dll），只在使用者設定的遊戲資料夾裡才採信，避免把一般程式誤認成遊戲
        self.id, self.name, self.hint, self._test, self.weak = id, name, hint, test, weak

    def detect(self, folder):
        try:
            return {} if self._test(folder) else None
        except (OSError, struct.error):
            return None


OTHER_ADAPTERS = [
    _Simple("rgss", "RPG Maker XP/VX/VX Ace",
            "RPG Maker XP/VX/VX Ace 沒辦法自動掛載翻譯。" + MTOOL_HINT,
            lambda f: exists(f, "Game.ini") and (_has_ext(f, ".rgssad", ".rgss2a", ".rgss3a")
                                                 or any(n.upper().startswith("RGSS") for n in listdir(f))
                                                 or exists(f, "System", "RGSS301.dll"))),
    _Simple("kirikiri", "吉里吉里（KiriKiri）",
            "吉里吉里沒辦法自動掛載翻譯。" + MTOOL_HINT,
            lambda f: _has_ext(f, ".xp3")),
    _Simple("tyrano", "TyranoScript",
            "TyranoScript 沒辦法自動掛載翻譯。" + MTOOL_HINT,
            lambda f: exists(f, "tyrano") or exists(f, "data", "scenario")
            or exists(f, "resources", "app", "tyrano"), weak=True),
    _Simple("nwjs-packed", "NW.js 封裝遊戲（多半是 RPG Maker MV/MZ）",
            "遊戲資料被包進 exe 裡，沒辦法裝翻譯外掛。" + MTOOL_HINT,
            lambda f: exists(f, "nw.dll") or exists(f, "www") or exists(f, "Game_boxed.exe"), weak=True),
    _Simple("pgmmv", "Pixel Game Maker MV",
            "Pixel Game Maker MV 沒辦法自動掛載翻譯。" + MTOOL_HINT,
            lambda f: exists(f, "libcocos2d.dll") and exists(f, "Resources"), weak=True),
    _Simple("renpy", "Ren'Py",
            "Ren'Py 還沒支援自動翻譯。" + MTOOL_HINT,
            lambda f: exists(f, "renpy") and exists(f, "game")),
    _Simple("godot", "Godot",
            "Godot 沒辦法自動掛載翻譯。MTool 新版支援 Godot 4：" + MTOOL_HINT,
            lambda f: _has_ext(f, ".pck") or _godot_embedded(f)),
    _Simple("unreal", "Unreal Engine",
            "Unreal 的文字包在加密或壓縮的資料包裡，沒辦法自動翻譯。" + OCR_HINT,
            lambda f: exists(f, "Engine", "Binaries") or exists(f, "Engine", "Content")),
]
