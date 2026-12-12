"""RPG Maker MV / MZ：裝 mtt_translate.js 外掛，文字顯示時換成譯文。

- 外掛放在 js/plugins/MTT_Translate.js，並在 js/plugins.js 最後加一筆（原檔備份成 plugins.js.mtt-backup）。
- 譯文存在 index.html 旁邊的 mtt_translation.json。安裝時先併入遊戲資料夾裡 MTool 的翻譯檔（簡體轉繁體），
  剩下的整批翻好：之後直接開遊戲就是中文，不用開翻譯中心。
- 資料被封裝（Enigma 等單一 exe）的遊戲看不到 js 資料夾，交給 PackedRPGMakerAdapter 說明。
"""
import json
import os
import shutil

from runtime import resource_path
from translator import read_json, write_json_atomic
from translator.engines import to_traditional

from . import names, rpgmaker_text
from .base import Adapter, InstallError, exists, listdir

PLUGIN_NAME = "MTT_Translate"
TRANSLATION_FILE = "mtt_translation.json"
BACKUP_SUFFIX = ".mtt-backup"
PLUGIN_ENTRY = {"name": PLUGIN_NAME, "status": True,
                "description": "遊戲翻譯中心：文字顯示時換成譯文", "parameters": {}}


def web_dir(folder):
    """index.html 所在的資料夾：MV 通常是 www/，MZ 與部分 MV 是遊戲資料夾本身。"""
    for web in (os.path.join(folder, "www"), folder):
        if exists(web, "js", "plugins.js") and exists(web, "index.html"):
            return web
    return None


def detect(folder):
    web = web_dir(folder)
    if not web:
        return None
    if exists(web, "js", "rmmz_core.js"):
        return dict(web=web, version="MZ")
    if exists(web, "js", "rpg_core.js"):
        return dict(web=web, version="MV")
    return None


# ---------------------------------------------------------------- plugins.js

def read_plugins(path):
    """plugins.js 是 `var $plugins = [ ... ];`：回傳 (陣列前的文字, 外掛清單)。看不懂就丟 InstallError，絕不亂改。"""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        raise InstallError("plugins.js 的格式看不懂，為了不弄壞遊戲，沒有安裝")
    try:
        plugins = json.loads(text[start:end + 1])
    except ValueError as e:
        raise InstallError(f"plugins.js 的格式看不懂，為了不弄壞遊戲，沒有安裝：{e}") from e
    if not isinstance(plugins, list):
        raise InstallError("plugins.js 的格式看不懂，為了不弄壞遊戲，沒有安裝")
    return text[:start], plugins


def write_plugins(path, head, plugins):
    """照 RPG Maker 編輯器的寫法：一個外掛一行。"""
    body = ",\n".join(json.dumps(p, ensure_ascii=False) for p in plugins)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{head}[\n{body}\n];\n")
    os.replace(tmp, path)


def _plugin_source():
    return resource_path(os.path.join("games", "mtt_translate.js"))


def plugin_enabled(web):
    """外掛有啟用、而且是目前版本（內容不同就當作沒裝，自動安裝會換成新版）。"""
    try:
        _, plugins = read_plugins(os.path.join(web, "js", "plugins.js"))
        with open(os.path.join(web, "js", "plugins", PLUGIN_NAME + ".js"), "rb") as a, \
                open(_plugin_source(), "rb") as b:
            current = a.read() == b.read()
    except (OSError, InstallError):
        return False
    return current and any(isinstance(p, dict) and p.get("name") == PLUGIN_NAME and p.get("status")
                           for p in plugins)


# ---------------------------------------------------------------- 翻譯檔

def mtool_maps(folder):
    """遊戲資料夾裡 MTool 的翻譯檔：{原文: 譯文} 且至少有一條真的翻過。"""
    for name in listdir(folder):
        if not name.lower().endswith(".json") or name in ("package.json", TRANSLATION_FILE):
            continue
        path = os.path.join(folder, name)
        if os.path.getsize(path) > 200_000_000:  # 不合理的大檔不讀，避免吃光記憶體
            continue
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data and all(isinstance(v, str) for v in data.values()):
            pairs = {k: v for k, v in data.items() if v and v != k}
            if pairs:
                yield name, to_tw(pairs)


def to_tw(pairs):
    """譯文是簡體就轉成台灣用語繁體；本來就是繁體的原樣回傳（再轉一次反而可能改錯字）。"""
    try:
        import opencc
    except ImportError:
        return pairs
    values = list(pairs.values())
    blob = "\n".join(values[::max(1, len(values) // 500)])
    s2t, t2s = opencc.OpenCC("s2t").convert(blob), opencc.OpenCC("t2s").convert(blob)
    diff = lambda other: sum(a != b for a, b in zip(blob, other))  # noqa: E731
    if diff(s2t) <= diff(t2s):
        return pairs
    return {k: to_traditional(v) for k, v in pairs.items()}


def split_lines(pairs):
    """MTool 以整段對話為一條；行數對得上的拆成逐行，同一行在別段出現也用得到。"""
    for k, v in pairs.items():
        src, dst = k.splitlines(), v.splitlines()
        if len(src) == len(dst) > 1:
            for a, b in zip(src, dst):
                if a.strip() and b.strip():
                    yield a.strip(), b.strip()


def import_mtool_maps(folder, web, log=print):
    """把 MTool 翻譯檔併進 mtt_translation.json；已有的譯文不覆蓋（可能是使用者改過的）。"""
    target = os.path.join(web, TRANSLATION_FILE)
    merged = {}
    if os.path.exists(target):
        try:
            merged = read_json(target)
        except (OSError, ValueError) as e:
            raise InstallError(f"{TRANSLATION_FILE} 壞掉了，請先移走再安裝：{e}") from e
    added = 0
    for name, pairs in mtool_maps(folder):
        before = len(merged)
        for k, v in pairs.items():
            merged.setdefault(k, v)
        for k, v in split_lines(pairs):
            merged.setdefault(k, v)
        added += len(merged) - before
        log(f"匯入 MTool 翻譯檔 {name}：新增 {len(merged) - before:,} 條")
    if added or not os.path.exists(target):
        write_json_atomic(target, merged)
    return added


def translate_consistently(web, lines, translate, log=print):
    """先翻人名、定下譯名，再翻全部：同一個人在整款遊戲裡叫法一致。回傳翻譯結果。"""
    store = os.path.join(web, TRANSLATION_FILE)
    people = [n for n in rpgmaker_text.names(web) if names.usable(n)]
    mapping = read_json(store)
    if any(n not in mapping for n in people):
        result = translate(people, store, log)
        if result.get("stopped"):
            return result
        mapping = read_json(store)
    terms, redo = names.unify(people, mapping)
    old = {k: mapping.pop(k) for k in redo}
    mapping.update(terms)
    write_json_atomic(store, mapping)
    log(f"人名 {len(terms):,} 個；叫法不一致、重翻 {len(old):,} 條")
    try:
        return translate(lines, store, log, glossary=terms)
    finally:
        now = read_json(store)
        wanted = set(lines)     # 整段的舊譯文不放回去：逐行的新譯文會接手；沒重翻成的單行才用舊的頂著
        back = {k: v for k, v in old.items() if k in wanted and now.get(k, k) == k}
        if back:
            write_json_atomic(store, {**now, **back})


def install(folder, info, log=print, translate=None):
    """translate：整批翻譯函式；沒給就只裝外掛、匯入 MTool 譯文。翻完才啟用外掛：中途停掉下次會接著翻。"""
    web = info["web"]
    js = os.path.join(web, "js")
    plugins_js = os.path.join(js, "plugins.js")
    try:
        head, plugins = read_plugins(plugins_js)
        n = import_mtool_maps(folder, web, log)
        failed = 0
        if translate:
            lines = rpgmaker_text.lines(web, plugins)
            log(f"共 {len(lines):,} 行文字")
            result = translate_consistently(web, lines, translate, log)
            if result.get("stopped"):
                raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
            failed = result.get("failed", 0)
        backup = plugins_js + BACKUP_SUFFIX
        if not os.path.exists(backup):
            shutil.copy2(plugins_js, backup)
        os.makedirs(os.path.join(js, "plugins"), exist_ok=True)
        shutil.copyfile(_plugin_source(),
                        os.path.join(js, "plugins", PLUGIN_NAME + ".js"))
        plugins = [p for p in plugins if not (isinstance(p, dict) and p.get("name") == PLUGIN_NAME)]
        plugins.append(PLUGIN_ENTRY)  # 放最後：別的外掛改過的視窗函式也會經過翻譯
        write_plugins(plugins_js, head, plugins)
    except OSError as e:
        raise InstallError(f"寫入遊戲資料夾失敗（沒有權限或檔案被鎖住？）：{e}") from e
    return f"完成（RPG Maker {info['version']}" + (f"，匯入 MTool 譯文 {n:,} 條" if n else "") + \
        (f"，{failed:,} 行翻譯失敗保留原文" if failed else "") + "）"


def uninstall(info):
    """還原 plugins.js、移除外掛檔；翻譯檔保留（下次裝回來還能用）。"""
    js = os.path.join(info["web"], "js")
    backup = os.path.join(js, "plugins.js" + BACKUP_SUFFIX)
    if os.path.exists(backup):
        os.replace(backup, os.path.join(js, "plugins.js"))
    plugin = os.path.join(js, "plugins", PLUGIN_NAME + ".js")
    if os.path.exists(plugin):
        os.remove(plugin)


class RPGMakerAdapter(Adapter):
    id, name = "rpgmaker", "RPG Maker MV/MZ"
    install_while_running = False   # 執行中的外掛會把記憶體裡的譯文存回翻譯檔，蓋掉剛翻好的
    needs_translator = True

    def detect(self, folder):
        return detect(folder)

    def describe(self, game):
        return f"RPG Maker {game.info['version']}"

    def is_installed(self, game):
        return plugin_enabled(game.info["web"])

    def install(self, game, log=print, translate=None):
        return install(game.root, game.info, log, translate)

    def can_uninstall(self, game):
        return os.path.exists(os.path.join(game.info["web"], "js", "plugins.js" + BACKUP_SUFFIX))

    def uninstall(self, game, log=print):
        uninstall(game.info)
        return "已還原成原版（譯文留在 mtt_translation.json，之後重新安裝不用重翻）"
