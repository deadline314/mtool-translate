"""從 RPG Maker MV/MZ 的 data/*.json、scenario/*.json、plugins.js 與自製腳本抽出畫面上會出現的文字（逐行、去重），給整批預翻用。

譯文只在「顯示時」替換（mtt_translate.js），遊戲資料本身不改，所以多抽幾句只是多翻、不會弄壞遊戲；
寧可多抽。以行為單位：外掛查不到整段時會逐行組合。
"""
import glob
import json
import os
import re
import struct

from translator import read_json
from translator.text import needs_translation

from .names import KANA, NAME_TAG

NAME_FIELDS = ("name", "nickname", "profile", "description", "message1", "message2", "message3", "message4")
DB_FILES = {"Actors", "Classes", "Skills", "Items", "Weapons", "Armors", "Enemies", "States"}
SKIP_FILES = {"Animations", "Tilesets", "MapInfos"}     # 只有編輯器看得到的名稱
SYSTEM_FIELDS = ("gameTitle", "currencyUnit", "terms", "elements", "skillTypes", "weaponTypes", "armorTypes", "equipTypes")
EVB_FILE = re.compile(rb"((?:[^\0-\x1f]\0|[^\0][^\0])+?\.\0(?:\w\0)+)\0\0\x02(?=.{53})", re.S)
MAP_FILE = re.compile(r"^Map\d+$")
# 程式裡的字串；註解也要認得（但不取），裡面的引號才不會被當成字串開頭
STRING_LITERAL = re.compile(r'/\*.*?\*/|//[^\n]*|"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'|`((?:[^`\\]|\\.)*)`', re.S)
NOT_TEXT = re.compile(r"\.(png|jpe?g|webp|ogg|m4a|wav|mp3|mp4|webm|json|js|csv|txt|ttf|otf|woff2?)\s*$", re.I)
# 選項附的條件「if(s[1])はい」「en(v[2]>=3)いいえ」（ChoiceEX 系外掛）：畫面上只有後面的字
CHOICE_CONDITION = re.compile(r"\\?(?<![A-Za-z])(?:if|en)\((?:[^()]|\([^()]*\))*\)")
# index.html 另外載入的自製腳本（引擎本身與函式庫不算），以及腳本裡的資料夾名稱（"Note/"）
OWN_SCRIPT = re.compile(r'src="(js/(?!(?:rpg|rmmz)_|plugins\.js|main\.js)[^"/]+\.js)"')
FOLDER = re.compile(r"^[\w-]+/$")
OWN_PLUGIN = "MTT_Translate"
MAX_LINE = 400            # 比這長的多半是程式或資料，不是台詞

TEMPLATE_HOLE = re.compile(r"\$\{(?:[^{}]|\{[^{}]*\})*\}")     # 樣板字串填值的地方：「残り${sec}秒」

SPEAKER, CHOICES, TEXT, SCROLL_TEXT = 101, 102, 401, 405
SET_NAME, SET_NICKNAME, SET_PROFILE = 320, 324, 325
COMMENT, COMMENT_MORE = 108, 408
# 外掛從事件註解、備註欄讀來顯示的字：「<ActiveMessage:だれかいる>」「info:いりぐち,40」
TAG = re.compile(r"<\w+\s*[:：]\s*([^<>]+)>|(?:^|\s)[A-Za-z_]+[:：]([^\s,<>]+)")
VARIABLE, SCRIPT, SCRIPT_MORE, PLUGIN_MV, PLUGIN_MZ = 122, 355, 655, 356, 357


def nested_strings(v):
    """任意巢狀資料裡的字串；外掛參數常把 JSON 再包成字串，一併拆開。"""
    if isinstance(v, str):
        if v[:1] in "[{\"" and v[-1:] in "]}\"" and len(v) > 1:
            try:
                yield from nested_strings(json.loads(v))
                return
            except ValueError:
                pass
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from nested_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from nested_strings(x)


def _literals(code):
    for m in STRING_LITERAL.finditer(code):
        text = next((g for g in m.groups() if g is not None), None)
        for part in TEMPLATE_HOLE.split(text or ""):      # 填了值的整句查不到，分段翻：外掛會以數字為界分段查
            if part:
                yield part.replace("\\n", "\n").replace("\\\\", "\\")


def _tagged(text):
    for m in TAG.finditer(text if isinstance(text, str) else ""):
        yield m.group(1) or m.group(2)


def _command(c):
    code, p = c["code"], c["parameters"]
    if code in (TEXT, SCROLL_TEXT):
        yield from p[:1]
    elif code == SPEAKER:
        yield from p[4:5]
    elif code == CHOICES:
        for s in p[0] if p and isinstance(p[0], list) else ():
            yield CHOICE_CONDITION.sub("", s) if isinstance(s, str) else s
    elif code in (SET_NAME, SET_NICKNAME, SET_PROFILE):
        yield from p[1:2]


def _loose_command(c):
    """程式與外掛指令裡的字串：有假名才收（其他多半是檔名、代號）。"""
    code, p = c["code"], c["parameters"]
    if code in (SCRIPT, SCRIPT_MORE) and p and isinstance(p[0], str):
        yield from _literals(p[0])
    elif code == VARIABLE and len(p) > 4 and isinstance(p[4], str):
        yield from _literals(p[4])
    elif code in (COMMENT, COMMENT_MORE):
        yield from _tagged(p[0] if p else "")
    elif code == PLUGIN_MV and p and isinstance(p[0], str):
        yield from re.findall(r'"([^"]+)"', p[0])
        for arg in p[0].split(" ")[1:]:
            yield from {arg: None, **dict.fromkeys(arg.split(","))}     # 「はい,いいえ」：選項清單
    elif code == PLUGIN_MZ and len(p) > 3:
        yield from nested_strings(p[3])


def _commands(v):
    if isinstance(v, dict):
        if isinstance(v.get("code"), int) and isinstance(v.get("parameters"), list):
            yield v
        else:
            for x in v.values():
                yield from _commands(x)
    elif isinstance(v, list):
        for x in v:
            yield from _commands(x)


def _document(name, doc):
    """(字串, 是否確定是畫面文字)"""
    if name in DB_FILES and isinstance(doc, list):
        for row in doc:
            if isinstance(row, dict):
                for f in NAME_FIELDS:
                    yield row.get(f), True
                for s in _tagged(row.get("note")):
                    yield s, False
    elif name == "System" and isinstance(doc, dict):
        for f in SYSTEM_FIELDS:
            for s in nested_strings(doc.get(f)):
                yield s, True
    elif MAP_FILE.match(name) or name in ("CommonEvents", "Troops"):
        if isinstance(doc, dict):
            yield doc.get("displayName"), True
            for e in doc.get("events") or ():
                for s in _tagged(e.get("note") if isinstance(e, dict) else ""):
                    yield s, False
        for c in _commands(doc):
            for s in _command(c):
                yield s, True
            for s in _loose_command(c):
                yield s, False
    else:                               # 外掛自己的資料檔；劇情檔（scenario）裡也是事件指令
        for c in _commands(doc):
            for s in _command(c):
                yield s, True
        for s in nested_strings(doc):
            yield s, False


def _plugin_code(web, name):
    """外掛程式裡寫死的字串（自製選單的標題常在這裡）。"""
    try:
        with open(os.path.join(web, "js", "plugins", f"{name}.js"), encoding="utf-8-sig", errors="ignore") as f:
            yield from _literals(f.read())
    except OSError:
        return


def _own_scripts(web):
    """自製腳本裡寫死的字串，加上腳本會讀的文字檔（"Note/" → Note/*.txt）。"""
    def read(path):
        try:
            with open(path, encoding="utf-8-sig", errors="ignore") as f:
                return f.read()
        except OSError:
            return ""

    for src in OWN_SCRIPT.findall(read(os.path.join(web, "index.html"))):
        for s in _literals(read(os.path.join(web, src))):
            yield s
            if FOLDER.match(s):
                for path in sorted(glob.glob(os.path.join(glob.escape(web), s, "*.txt"))):
                    yield read(path)


def _embedded(web):
    """用 Enigma Virtual Box 把 data 資料夾塞進 exe 的遊戲：照檔案表依序切出每個 json。外掛照樣掛得上，exe 不用改。
    ponytail: 只讀沒壓縮的；打包時選了壓縮的切出來不是 json，會被跳過"""
    for exe in glob.glob(os.path.join(glob.escape(web), "*.exe")):
        with open(exe, "rb") as f:
            data = f.read()
        start = data.find(b"EVB\0")
        if start < 0:
            continue
        # 檔案表是一串「UTF-16 檔名、類型 2、53 位元組的屬性（結尾 4 位元組是大小）」，內容接在表後面、照同樣的順序排
        entries, at = [], start
        while m := EVB_FILE.search(data, at, at + 1024):        # 1 KB 內沒有下一筆就是離開檔案表了
            at = m.end() + 53
            entries.append((m.group(1).decode("utf-16-le", "replace"), struct.unpack_from("<I", data, at - 4)[0]))
        at += 4
        for name, size in entries:
            stem, ext = os.path.splitext(name)
            if ext.lower() == ".json" and stem not in SKIP_FILES:
                try:
                    yield stem, json.loads(data[at:at + size].decode("utf-8-sig"))
                except (ValueError, RecursionError):
                    pass
            at += size


def _documents(web):
    root = glob.escape(web)
    if not os.path.isdir(os.path.join(web, "data")):
        yield from _embedded(web)
    for path in sorted(glob.glob(os.path.join(root, "data", "*.json")) + glob.glob(os.path.join(root, "scenario", "*.json"))):
        name = os.path.splitext(os.path.basename(path))[0]
        if name in SKIP_FILES:
            continue
        try:
            yield name, read_json(path)
        except (OSError, ValueError, RecursionError):
            continue


def names(web):
    """人名：角色表、對話的說話者、對話框名牌（去重）。"""
    found = {}
    for name, doc in _documents(web):
        if name == "Actors" and isinstance(doc, list):
            got = [a.get("name") for a in doc if isinstance(a, dict)]
        else:
            got = []
            for c in _commands(doc):
                for s in _command(c) if c["code"] in (SPEAKER, TEXT) else ():
                    if isinstance(s, str):
                        got += [s] if c["code"] == SPEAKER else NAME_TAG.findall(s)
        found.update((s.strip(), None) for s in got if isinstance(s, str) and s.strip())
    return list(found)


def _language_file(web, params):
    """多語言外掛（IAVRA_MasterLocalization）：台詞放在 {lang}.json，地圖裡只有「#{key}」代號。讀預設（第一個）語言的檔。"""
    path, langs = (params or {}).get("File Path", ""), (params or {}).get("Languages", "")
    if "{lang}" not in path or not langs.strip():
        return None
    try:
        return read_json(os.path.join(web, path.replace("{lang}", langs.split(",")[0].strip())))
    except (OSError, ValueError):
        return None


def lines(web, plugins=()):
    """要翻的每一行（去頭尾空白、去重、照出現順序）。讀不懂的檔案跳過：那些字遊戲中會照常顯示原文。"""
    seen = {}

    def add(s, sure):
        if not isinstance(s, str) or (not sure and (not KANA.search(s) or NOT_TEXT.search(s))):
            return
        for line in s.splitlines():
            line = line.strip()
            if len(line) >= 2 and len(line) <= MAX_LINE and needs_translation(line, "ja"):
                seen.setdefault(line, None)

    for name, doc in _documents(web):
        for s, sure in _document(name, doc):
            add(s, sure)
    for s in _own_scripts(web):
        for line in s.splitlines():
            add(line, False)
    for p in plugins:
        if isinstance(p, dict) and p.get("status"):
            for s in nested_strings(p.get("parameters")):
                add(s, False)
            for s in nested_strings(_language_file(web, p.get("parameters"))):
                add(s, False)
            if p.get("name") != OWN_PLUGIN:
                for s in _plugin_code(web, p.get("name")):
                    add(s, False)
    return list(seen)
