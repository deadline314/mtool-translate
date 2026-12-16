"""Unity：裝 BepInEx + XUnity.AutoTranslator，翻譯送到遊戲翻譯伺服器（CustomTranslate）。

Mono 裝 BepInEx 5、IL2CPP 裝 BepInEx 6（bleeding edge）；依 Unity 版本放中文 TextMeshPro 字型，Unity 6 改裝字型外掛（mtt_font.cs）。
已經用任何方式（BepInEx、MelonLoader、ReiPatcher）裝過 XUnity 的遊戲視為已安裝，不重複安裝。
有給 translate 時把遊戲資料裡的文字先整批翻好（見 unity_text.py）；沒抽到的由 XUnity 在遊戲中翻，翻譯中心沒開就用 Google。
"""
import os
import re
import shutil
import struct
import subprocess
import zipfile

from runtime import resource_path
from translator import read_json

from . import names, unity_text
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
FONT_PLUGIN = "MTT_Font.dll"
TRANSLATION_FILE = "mtt_translation.json"     # 預翻結果，放在 BepInEx（或 AutoTranslator）資料夾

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


# BepInEx 6（be.793）內附的 Cpp2IL 讀得懂的 IL2CPP metadata 版本上限；更新的 Unity（6000.6 是 108）裝了也載不起來
MAX_METADATA = 106


def metadata_version(data):
    """IL2CPP 的 global-metadata.dat 版本；讀不到或被加密（開頭不是 AF 1B B1 FA）回傳 0。"""
    try:
        with open(os.path.join(data, "il2cpp_data", "Metadata", "global-metadata.dat"), "rb") as f:
            head = f.read(8)
    except OSError:
        return 0
    return struct.unpack("<i", head[4:])[0] if len(head) == 8 and head[:4] == b"\xaf\x1b\xb1\xfa" else 0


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
    il2cpp = exists(folder, "GameAssembly.dll")
    return dict(il2cpp=il2cpp, bits=bits, version=version, metadata=metadata_version(data) if il2cpp else 0)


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
    return ""      # Unity 6 的那包只有簡體字，改用系統字型（install_system_font）


def is_unity6(version):
    return version.startswith("6000.")


def _csc():
    """Windows 內建的 C# 編譯器（.NET Framework 4）。"""
    net = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET")
    paths = (os.path.join(net, d, "v4.0.30319", "csc.exe") for d in ("Framework64", "Framework"))
    return next(filter(os.path.exists, paths), "")


def install_system_font(folder, il2cpp, log=print):
    """Unity 6：編譯並放入 mtt_font.cs，缺的中文字用微軟正黑體補。做不到就算了，遊戲照常能玩。回傳是否裝好。"""
    core = os.path.join(folder, "BepInEx", "core")
    if il2cpp:
        lib = os.path.join(folder, "dotnet")
        refs = [os.path.join(core, n) for n in ("BepInEx.Core.dll", "BepInEx.Unity.IL2CPP.dll", "Il2CppInterop.Runtime.dll")]
        refs += [os.path.join(lib, n) for n in ("System.Private.CoreLib.dll", "System.Runtime.dll", "netstandard.dll")]
        flags = ["-nostdlib", "-noconfig", "-define:IL2CPP"]
    else:
        data = next((d for d in listdir(folder) if d.endswith("_Data") and exists(folder, d, "Managed")), "")
        lib = os.path.join(folder, data, "Managed")
        refs = [os.path.join(core, "BepInEx.dll")]
        refs += [os.path.join(lib, n) for n in ("UnityEngine.dll", "UnityEngine.CoreModule.dll", "netstandard.dll")]
        flags = []
    csc, out = _csc(), os.path.join(folder, "BepInEx", "plugins", FONT_PLUGIN)
    if not csc or not all(map(os.path.exists, refs)):
        log("缺少編譯字型外掛要的檔案，跳過（缺字可能顯示成方框）")
        return False
    os.makedirs(os.path.dirname(out), exist_ok=True)
    try:
        r = subprocess.run([csc, "-nologo", "-target:library", "-optimize", "-out:" + out, *flags, *("-r:" + p for p in refs),
                            resource_path(os.path.join("games", "mtt_font.cs"))],
                           capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"字型外掛編譯失敗，跳過：{e}")
        return False
    if r.returncode:
        log(f"字型外掛編譯失敗，跳過：{(r.stdout + r.stderr).decode('mbcs', 'replace')[:300]}")
    return r.returncode == 0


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
            # 只補缺字：整段換字型會改掉遊戲原本的字體和字距，版面容易跑掉
            tmp_font = f"FallbackFontTextMeshPro={name}"
        cfg = os.path.join(folder, "BepInEx", "config", "AutoTranslatorConfig.ini")
        os.makedirs(os.path.dirname(cfg), exist_ok=True)
        with open(cfg, "w", encoding="utf-8") as f:
            # 不設 OverrideFont：遊戲的動態字型缺字時 Unity 會自己找系統字型補，字體大小維持原樣
            f.write(CONFIG.format(lang=lang, url=url, tmp_font=tmp_font, ugui_font=""))
    except OSError as e:
        raise InstallError(f"寫入遊戲資料夾失敗（遊戲開著或沒有權限？）：{e}") from e
    kind = "IL2CPP" if info["il2cpp"] else "Mono"
    return f"完成（{kind} {info['bits']}，Unity {info['version'] or '?'}" + \
           ("，沿用原有 BepInEx" if has_core else "") + (f"，字型 {name}" if src else "") + "）"


def xunity_config(folder):
    """XUnity 的設定檔：BepInEx 版與 ReiPatcher 版位置不同；還沒產生時回傳 None。"""
    for parts in (("BepInEx", "config", "AutoTranslatorConfig.ini"), ("AutoTranslator", "Config.ini")):
        if exists(folder, *parts):
            return os.path.join(folder, *parts)
    return None


def _setting(text, key):
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip() if m else ""


def _put(text, key, value, after):
    """設定 key=value：有這一行就改，沒有就加在 after 那一行下面（同一個區段）。"""
    if re.search(rf"^{key}=", text, re.M):
        return re.sub(rf"^{key}=.*$", lambda _: f"{key}={value}", text, flags=re.M)
    return re.sub(rf"^{after}=.*$", lambda m: f"{m.group()}\n{key}={value}", text, count=1, flags=re.M)


def _keep_game_font(text):
    """以前把我們的 arialuni 字型包設成整段替換；改成備援，遊戲原本的字體和大小不變。同一包不能兩邊都設。"""
    override = _setting(text, "OverrideFontTextMeshPro")
    if override.startswith("arialuni_sdf") and not _setting(text, "FallbackFontTextMeshPro"):
        text = _put(text, "FallbackFontTextMeshPro", override, after="OverrideFontTextMeshPro")
        text = _put(text, "OverrideFontTextMeshPro", "", after="OverrideFont")
    return text


def repair_config(path, il2cpp, version=""):
    """以前裝的設定補正：翻譯中心沒開也要能翻、字型改回只補缺字。只動接到翻譯中心的設定，別人自訂的不碰。"""
    with open(path, encoding="utf-8-sig") as f:
        old = text = f.read()
    if _setting(text, "Endpoint") != "CustomTranslate" or SERVER_URL not in text:
        return False
    if not _setting(text, "FallbackEndpoint"):
        text = _put(text, "FallbackEndpoint", "GoogleTranslateV2", after="Endpoint")
    fallback, override = (_setting(text, k) for k in ("FallbackFontTextMeshPro", "OverrideFontTextMeshPro"))
    if is_unity6(version):      # 字型包在 Unity 6 缺繁體字或讓文字消失，改由字型外掛補
        for key, value in (("FallbackFontTextMeshPro", fallback), ("OverrideFontTextMeshPro", override)):
            if value.startswith("arialuni_sdf"):
                text = _put(text, key, "", after="OverrideFont")
    else:
        text = _keep_game_font(text)
    text = re.sub(r"^Language=zh[ \t]*$", "Language=zh-TW", text, flags=re.M)      # Google 不認得 zh
    text = re.sub(r"^OverrideFont=Microsoft JhengHei[ \t]*$", "OverrideFont=", text, flags=re.M)
    if text == old:
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def go_offline(cfg, folder, version, log=print):
    """只用本地模型：遊戲中不再連任何翻譯服務（別人裝的 XUnity 多半設成 Google 翻英文），畫面文字全靠預翻檔。原設定留備份。"""
    with open(cfg, encoding="utf-8-sig") as f:
        old = text = f.read()
    text = _put(text, "FallbackEndpoint", "", after="Endpoint")
    for key, value in (("Endpoint", ""), ("Language", "zh-TW")):
        text = _put(text, key, value, after=key)
    text = re.sub(r"^OverrideFont=Microsoft JhengHei[ \t]*$", "OverrideFont=", text, flags=re.M)     # 以前版本設的
    text = _keep_game_font(text)
    if not is_unity6(version) and not _setting(text, "FallbackFontTextMeshPro") and \
            not _setting(text, "OverrideFontTextMeshPro") and font_for(version):
        name = font_for(version)
        src = font_file(name, log)
        if src:
            shutil.copy2(src, os.path.join(folder, name))
            text = _put(text, "FallbackFontTextMeshPro", name, after="OverrideFont")
    if text != old:
        if not os.path.exists(cfg + ".mtt-backup"):
            shutil.copy2(cfg, cfg + ".mtt-backup")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(text)


def pretranslate(folder, translate, log=print):
    """抽出遊戲資料裡的日文整批翻好，寫成 XUnity 的翻譯檔：句子一出現就是中文。回傳說明。"""
    cfg = xunity_config(folder)
    if not cfg:
        return ""
    found = list(dict.fromkeys(unity_text.strings(folder)))
    todo = unity_text.lines(found)
    if not todo:
        return "，資料裡找不到可預翻的文字（遊戲中即時翻譯）"
    log(f"共 {len(todo):,} 行文字")
    base = os.path.join(folder, "AutoTranslator" if os.path.basename(cfg) == "Config.ini" else "BepInEx")
    store = os.path.join(base, TRANSLATION_FILE)
    result = names.translate_consistently(store, [], todo, translate, log)
    if result.get("local_only"):
        go_offline(cfg, folder, (detect(folder) or {}).get("version", ""), log)
    with open(cfg, encoding="utf-8-sig") as f:
        lang = _setting(f.read(), "Language") or "zh-TW"
    n = unity_text.write_xunity(os.path.join(base, "Translation", lang, "Text", "mtt_pretranslated.txt"), found, read_json(store))
    if result.get("stopped"):
        raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
    return f"，預先翻好 {n:,} 條"


class UnityAdapter(Adapter):
    id, name = "unity", "Unity"
    needs_translator = True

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
        if game.info.get("metadata", 0) > MAX_METADATA:
            return f"Unity 版本太新（IL2CPP metadata {game.info['metadata']}），BepInEx 還載不起來，等它更新"
        return None

    def install(self, game, log=print, translate=None):
        msg = install(game.root, game.info, log=log)
        try:
            cfg = xunity_config(game.root)
            if cfg and repair_config(cfg, game.info["il2cpp"], game.info["version"]):
                msg += "，已補正舊設定"
            if is_unity6(game.info["version"]) and install_system_font(game.root, game.info["il2cpp"], log):
                msg += "，缺字用微軟正黑體補"
            return msg + (pretranslate(game.root, translate, log) if translate else "")
        except OSError as e:
            raise InstallError(f"寫入遊戲資料夾失敗（遊戲開著或沒有權限？）：{e}") from e
