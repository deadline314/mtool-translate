"""Unity：裝 BepInEx + XUnity.AutoTranslator，翻譯送到遊戲翻譯伺服器（CustomTranslate）。

Mono 裝 BepInEx 5、IL2CPP 裝 BepInEx 6（bleeding edge）；依 Unity 版本放中文 TextMeshPro 字型。
已經用任何方式（BepInEx、MelonLoader、ReiPatcher）裝過 XUnity 的遊戲視為已安裝，不重複安裝。
"""
import os
import re
import shutil
import struct
import zipfile

from .base import Adapter, InstallError, cache_dir, download, exists, listdir

PACKAGES = {
    "bepinex5-x64": "https://github.com/BepInEx/BepInEx/releases/download/v5.4.23.6/BepInEx_win_x64_5.4.23.6.zip",
    "bepinex5-x86": "https://github.com/BepInEx/BepInEx/releases/download/v5.4.23.6/BepInEx_win_x86_5.4.23.6.zip",
    "bepinex6-il2cpp-x64": "https://builds.bepinex.dev/projects/bepinex_be/793/"
                           "BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.793%2Bdbc82f0.zip",
    "xunity-mono": "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/"
                   "XUnity.AutoTranslator-BepInEx-5.6.4.zip",
    "xunity-il2cpp": "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/"
                     "XUnity.AutoTranslator-BepInEx-IL2CPP-5.6.4.zip",
    "fonts": "https://github.com/bbepis/XUnity.AutoTranslator/releases/download/v5.6.4/"
             "TMP_Font_AssetBundles_2026-12-01.7z",
}
SERVER_URL = "http://127.0.0.1:6000/translate"

CONFIG = """[Service]
Endpoint=CustomTranslate
FallbackEndpoint=GoogleTranslateV2

[General]
Language={lang}
FromLanguage=ja

[Custom]
Url={url}
EnableShortDelay=True
DisableSpamChecks=True

[Behaviour]
{ugui_font}
{tmp_font}
"""

VERSION_RE = re.compile(rb"((?:20\d\d|6000|5)\.\d+\.\d+[abfpx]\d+)")


def pe_bits(path):
    """讀 PE 檔頭的 Machine 欄位：回傳 'x64' 或 'x86'。"""
    with open(path, "rb") as f:
        head = f.read(4096)
    off = struct.unpack_from("<I", head, 0x3C)[0]
    return "x64" if struct.unpack_from("<H", head, off + 4)[0] == 0x8664 else "x86"


def unity_version(data_dir):
    for name in ("globalgamemanagers", "data.unity3d", "mainData"):
        p = os.path.join(data_dir, name)
        if os.path.exists(p):
            with open(p, "rb") as f:
                m = VERSION_RE.search(f.read(512))
            if m:
                return m.group(1).decode()
    return ""


def detect(folder):
    """是 Unity 遊戲就回傳 dict(il2cpp, bits, version)，不是回傳 None。"""
    if not exists(folder, "UnityPlayer.dll"):
        return None
    data = next((os.path.join(folder, d) for d in listdir(folder)
                 if d.endswith("_Data") and os.path.isfile(os.path.join(folder, d[:-5] + ".exe"))), None)
    if not data:
        return None
    try:
        bits = pe_bits(os.path.join(folder, "UnityPlayer.dll"))
        version = unity_version(data)
    except (OSError, struct.error):
        return None
    return dict(il2cpp=exists(folder, "GameAssembly.dll"), bits=bits, version=version)


def font_for(version):
    """XUnity 字型包依 Unity 大版本分；回傳字型包檔名，猜不到回傳空字串。"""
    major = int(version.split(".")[0]) if version[:1].isdigit() else 0
    if major == 5 or 0 < major <= 2017:
        return "arialuni_sdf-u55to2017"
    if major == 2018:
        return "arialuni_sdf_u2018"
    if major in (2019, 2020):
        return "arialuni_sdf_u2019"
    if major == 2021:
        return "arialuni_sdf_u2021"
    if major in (2022, 2023):
        return "arialuni_sdf_u2022"
    if major >= 6000:
        return "arialuni_sdf_u6000"
    return ""


def has_xunity(folder):
    """BepInEx、MelonLoader、ReiPatcher（直接塞進 *_Data/Managed）三種裝法都算已安裝，避免兩套同時跑。"""
    if exists(folder, "BepInEx", "plugins", "XUnity.AutoTranslator") or exists(folder, "ReiPatcher"):
        return True
    if any(n.startswith("XUnity.AutoTranslator") for n in listdir(os.path.join(folder, "Mods"))):
        return True
    return any(exists(folder, d, "Managed", "XUnity.AutoTranslator.Plugin.Core.dll")
               for d in listdir(folder) if d.endswith("_Data"))


def fetch(key, log=print):
    return download(PACKAGES[key], log)


def font_file(name, log=print):
    folder = os.path.join(cache_dir(), "fonts")
    path = os.path.join(folder, name)
    if not os.path.exists(path):
        try:
            import py7zr
        except ImportError:
            log("沒有 py7zr，跳過中文字型（譯文可能出現方塊字）")
            return ""
        try:
            with py7zr.SevenZipFile(fetch("fonts", log)) as z:
                z.extractall(folder)
        except (OSError, py7zr.exceptions.ArchiveError) as e:
            log(f"字型解壓失敗，跳過：{e}")
            return ""
    return path if os.path.exists(path) else ""


def _unzip(path, dest):
    try:
        with zipfile.ZipFile(path) as z:
            z.extractall(dest)
    except zipfile.BadZipFile as e:
        os.remove(path)  # 下載不完整：刪掉，下次重新下載
        raise InstallError(f"套件檔損壞，已刪除，請再試一次：{os.path.basename(path)}") from e


def install(folder, info, lang="zh-TW", url=SERVER_URL, log=print):
    """回傳一行結果說明；已安裝或不支援時回傳說明而不動任何檔案。"""
    if has_xunity(folder):
        return "已經裝過 XUnity，跳過"
    if info["il2cpp"] and info["bits"] != "x64":
        return "32 位元 IL2CPP 還沒支援，跳過"
    has_core = exists(folder, "BepInEx", "core")
    try:
        if not has_core:
            _unzip(fetch("bepinex6-il2cpp-x64" if info["il2cpp"] else f"bepinex5-{info['bits']}", log), folder)
        _unzip(fetch("xunity-il2cpp" if info["il2cpp"] else "xunity-mono", log), folder)
        tmp_font, name = "", font_for(info["version"])
        src = font_file(name, log) if name else ""
        if src:
            shutil.copy2(src, os.path.join(folder, name))
            tmp_font = f"FallbackFontTextMeshPro={name}"
        cfg = os.path.join(folder, "BepInEx", "config", "AutoTranslatorConfig.ini")
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        with open(cfg, "w", encoding="utf-8") as f:
            # IL2CPP 版把 Font.CreateDynamicFontFromOSFont 裁掉了，設 OverrideFont 會讓介面元件處理失敗、整個不翻；
            # 不設的話遊戲的動態字型缺字時，Unity 會自己找系統字型補上
            ugui_font = "" if info["il2cpp"] else "OverrideFont=Microsoft JhengHei"
            f.write(CONFIG.format(lang=lang, url=url, tmp_font=tmp_font, ugui_font=ugui_font))
    except OSError as e:
        raise InstallError(f"寫入遊戲資料夾失敗（遊戲開著或沒有權限？）：{e}") from e
    kind = "IL2CPP" if info["il2cpp"] else "Mono"
    return f"完成（{kind} {info['bits']}，Unity {info['version'] or '?'}" + \
           ("，沿用原有 BepInEx" if has_core else "") + (f"，字型 {name}" if src else "") + "）"


class UnityAdapter(Adapter):
    id, name = "unity", "Unity"

    def detect(self, folder):
        return detect(folder)

    def describe(self, game):
        i = game.info
        return f"Unity {i['version'] or ''}（{'IL2CPP' if i['il2cpp'] else 'Mono'} {i['bits']}）".replace("  ", " ")

    def is_installed(self, game):
        return has_xunity(game.root)

    def unsupported_reason(self, game):
        if game.info["il2cpp"] and game.info["bits"] != "x64":
            return "32 位元 IL2CPP 的 Unity 遊戲還沒支援，改用 LunaTranslator 的畫面辨識"
        return None

    def install(self, game, log=print):
        return install(game.root, game.info, log=log)
