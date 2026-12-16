"""Pixel Game Maker MV：把 Resources/data/project.json 裡畫面上會顯示的文字翻好寫回去，打開就是中文。

project.json 通常用 Twofish 加密，金鑰附在 info.json；播放器也吃沒加密的檔，所以寫回去的是明文。
原檔改名成 project.json.mtt-backup；譯文存在 _mtt_pgmmv/translation.json，可直接編輯。
只翻 textList：物件、變數、動作的名稱是編輯器用的，玩家看不到。
"""
import base64
import json
import os
import shutil
import struct

from translator import read_json, write_json_atomic
from translator.text import needs_translation

from . import names
from .base import Adapter, InstallError, exists
from .twofish import decrypt_cbc

WORK, BACKUP, FONT = "_mtt_pgmmv", ".mtt-backup", "mtt_font"
IV = bytes.fromhex("A047E93D230A4C62A744B1A4EE857FBA")
SYSTEM_FONTS = ("msjh.ttc", "mingliu.ttc", "kaiu.ttf")


def _data(root, *name):
    return os.path.join(root, "Resources", "data", *name)


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def game_key(encoded):
    """info.json 的 key：CBC，每塊只做位元旋轉與對調。"""
    raw, last, out = base64.b64decode(encoded), IV, b""
    for i in range(0, len(raw) // 16 * 16, 16):
        a, b, c, d = struct.unpack("<4I", raw[i:i + 16])
        left, right = (lambda x: (x << 8 | x >> 24) & 0xFFFFFFFF), (lambda x: (x >> 8 | x << 24) & 0xFFFFFFFF)
        out += _xor(struct.pack("<4I", left(c), right(d), left(a), right(b)), last)
        last = raw[i:i + 16]
    return out.rstrip(b"\0")


def decrypt(data, key):
    """檔頭是 enc + 補了幾個位元組；實際金鑰的前幾位元組跟檔案長度 XOR 過。"""
    if data[:3] != b"enc":
        return data
    size, key = len(data) - 4 - data[3], bytearray(key)
    for i, b in enumerate(size.to_bytes(8, "little").rstrip(b"\0")):
        key[i] = key[i] ^ b or 1
    return decrypt_cbc(bytes(key), IV, data[4:])[:size]


def _leaves(nodes):
    for n in nodes:
        if n.get("children"):
            yield from _leaves(n["children"])
        elif not n.get("folder"):
            yield n


def texts(project):
    """[(文字項目, 語系)]，只留日文的。"""
    return [(t, lang) for t in _leaves(project.get("textList") or []) for lang, s in (t.get("text") or {}).items()
            if isinstance(s, str) and lang.startswith("ja") and needs_translation(s, "ja")]


def _state(root):
    try:
        return read_json(os.path.join(root, WORK, "state.json"))
    except (OSError, ValueError):
        return {}


def _stamp(root):
    s = os.stat(_data(root, "project.json"))
    return [s.st_size, s.st_mtime]


class PgmmvAdapter(Adapter):
    id, name = "pgmmv", "Pixel Game Maker MV"
    install_while_running = False
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        return {} if exists(folder, "libcocos2d.dll") and os.path.isfile(_data(folder, "project.json")) else None

    def unsupported_reason(self, game):
        return None

    def is_installed(self, game):
        try:
            return _state(game.root).get("stamp") == _stamp(game.root)
        except OSError:
            return False

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("Pixel Game Maker MV 要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        root, path = game.root, _data(game.root, "project.json")
        source = path + BACKUP if os.path.exists(path + BACKUP) and self.is_installed(game) else path
        log("解開遊戲資料…（約一分鐘）")
        try:
            with open(source, "rb") as f:
                data = f.read()
            project = json.loads(decrypt(data, game_key(read_json(_data(root, "info.json"))["key"]) if data[:3] == b"enc" else b""))
        except (ValueError, KeyError) as e:
            raise InstallError(f"解不開 project.json：{type(e).__name__}（可能是更新的加密方式）") from e
        found = texts(project)
        if not found:
            raise InstallError("遊戲資料裡找不到日文文字（可能畫成圖片，或已經是中文版）")
        os.makedirs(os.path.join(root, WORK), exist_ok=True)
        store = os.path.join(root, WORK, "translation.json")
        lines = list(dict.fromkeys(t["text"][lang] for t, lang in found))
        result = names.translate_consistently(store, [], lines, translate, log)
        if result.get("stopped"):
            raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
        mapping, used = read_json(store), set()
        for t, lang in found:
            t["text"][lang] = mapping.get(t["text"][lang], t["text"][lang])
            used.add(t.get("fontId"))
        self._fonts(root, project, used)
        with open(path + ".tmp", "w", encoding="utf-8", newline="") as f:
            json.dump(project, f, ensure_ascii=False, separators=(",", ":"))
        if source == path:      # 第一次裝，或遊戲更新過：現在這份就是原檔
            os.replace(path, path + BACKUP)
        os.replace(path + ".tmp", path)
        write_json_atomic(os.path.join(root, WORK, "state.json"), {"stamp": _stamp(root)})
        return f"已翻譯 {sum(mapping.get(s, s) != s for s in lines):,} / {len(lines):,} 條"

    @staticmethod
    def _fonts(root, project, used):
        """遊戲自帶的日文字型缺繁體字：顯示譯文的字型換成 Windows 內建的中文字型。"""
        fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        found = next((os.path.join(fonts, n) for n in SYSTEM_FONTS if exists(fonts, n)), None)
        if not found:
            return
        shutil.copyfile(found, os.path.join(root, "Resources", "fonts", FONT + ".ttf"))     # 播放器用 FreeType 讀，ttc 也行
        for font in _leaves(project.get("fontList") or []):
            for one in (font, *(font.get("localeSettings") or {}).values()) if font.get("id") in used else ():
                if not one.get("imageFontFlag"):
                    one["fontName"] = FONT

    def can_uninstall(self, game):
        return os.path.exists(_data(game.root, "project.json" + BACKUP))

    def uninstall(self, game, log=print):
        path = _data(game.root, "project.json")
        os.replace(path + BACKUP, path)
        for extra in (os.path.join(game.root, "Resources", "fonts", FONT + ".ttf"), os.path.join(game.root, WORK, "state.json")):
            if os.path.exists(extra):
                os.remove(extra)
        return f"已還原成原版（譯文留在 {WORK}，之後重新安裝不用重翻）"
