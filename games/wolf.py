"""WOLF RPG Editor：把遊戲文字翻好、直接寫回遊戲資料。

流程（遊戲要關著）：
1. UberWolfCli 解開文字封包（BasicData、MapData；整包 Data.wolf 的遊戲要整包解開），原封包改名成 *.mtt-backup。
   WOLF 找不到封包時會改讀同名資料夾，所以解開的資料夾就是之後遊戲讀的資料。
2. WolfTL 把文字抽成 JSON → 逐行翻譯（譯文存在 _mtt_wolf/translation.json，可直接編輯，中斷了下次接著翻）
   → 寫回 JSON → WolfTL 產生新的資料檔，覆蓋到 Data 資料夾。字型換成中文字型，避免中文字顯示不出來。
3. 還原：刪掉解開的資料夾、封包改回原名（資料夾版遊戲則把 _mtt_wolf/original 的原檔放回去）。

不能自動翻的情況（直接告訴使用者，不做出壞掉的翻譯）：
- 2.2 以前的 WOLF：不會自動載入遊戲旁邊的字型（2.x 的 Shift-JIS 資料要靠自製字型顯示中文，見 wolf_sjis.py）。
- 新版 WOLF Pro（3.5 以後）：加了防解包機制，解開的資料遊戲不讀。
工具：UberWolf / WolfTL（Sinflower，MIT 授權），第一次用時下載到 downloads/。
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

from translator import read_json, write_json_atomic
from translator.text import needs_translation

from . import names, wolf_sjis
from .base import Adapter, InstallError, download, exists, listdir
from .others import MTOOL_HINT
from .rpgmaker import mtool_maps

TOOLS = {
    "unpack": "https://github.com/Sinflower/UberWolf/releases/download/v0.6.4/UberWolfCli.exe",
    "wolftl": "https://github.com/Sinflower/WolfTL/releases/download/v0.6.2/WolfTL.exe",
}
TEXT_PACKS = ("BasicData", "MapData")    # 文字只在這兩包；圖片、音樂不用動
BACKUP = ".mtt-backup"
WORK = "_mtt_wolf"                       # 放在遊戲資料夾裡：譯文跟著遊戲走
TRANSLATION_FILE = "translation.json"
STATE_FILE = "state.json"
CHINESE_FONT = "Microsoft JhengHei"      # Windows 內建；遊戲原本的日文字型多半缺繁中字
# ponytail: 依實測（3.207 可以、3.717 不行）抓 3.5 為界；UberWolf 支援新版保護後再放寬
PRO_LIMIT = 3.5
SJIS_FROM = 2.2
TOOL_TIMEOUT = 1800                      # 整包 Data.wolf 可能好幾 GB
SPACE_FACTOR = 1.2                       # 整包解開前要有的空間：封包大小 × 這個倍數

NOT_FILE = re.compile(r"\.(png|jpe?g|bmp|gif|webp|ogg|wav|mp3|midi?|mp4|wmv|avi|ogv|txt|csv|dat|mps|"
                      r"ttf|otf|wolf|xxxxx)\s*$", re.I)
FACE_TAG = re.compile(r"^@\d+$")         # 對話開頭的 @1：頭像編號，不是文字
LINE_SPLIT = re.compile(r"(\r?\n)")
SJIS_HINT = "可以改用 MTool：" + MTOOL_HINT
GAME_TEXT_FIELDS = ("Title", "TitlePlus", "StartUpMsg", "TitleMsg")
CHINESE_FONTS = ("jhenghei", "yahei", "simhei", "simsun", "mingliu", "pmingliu", "noto sans tc", "noto sans sc",
                 "正黑", "雅黑", "黑体", "宋体", "明體", "細明")

# 指令代碼（WolfTL README）：哪些字串是畫面上的文字、哪些是被拿來查找的名稱
MESSAGE, CHOICES, STRING_COND, SET_STRING, PICTURE = 101, 102, 112, 122, 150
CALL_EVENT, SET_LABEL, JUMP_LABEL, DATABASE, CALL_BY_NAME = 210, 212, 213, 250, 300


# ---------------------------------------------------------------- 偵測

def exe_version(path):
    """WOLF 的 Game.exe 版本（例如 3.207、2.271）；讀不到回傳 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    v = ctypes.windll.version
    size = v.GetFileVersionInfoSizeW(path, None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not v.GetFileVersionInfoW(path, 0, size, buf):
        return None
    ptr, n = ctypes.c_void_p(), ctypes.c_uint()
    if not v.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(n)) or n.value < 4:
        return None
    lang = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ushort * 2)).contents
    key = f"\\StringFileInfo\\{lang[0]:04x}{lang[1]:04x}\\FileVersion"
    if not v.VerQueryValueW(buf, key, ctypes.byref(ptr), ctypes.byref(n)):
        return None
    return parse_version(ctypes.wstring_at(ptr.value, n.value).rstrip("\0"))


def parse_version(text):
    """'3.207.2023.714' → 3.207；'ver2.271' → 2.271；看不懂回傳 None。"""
    m = re.search(r"(\d+)\.(\d+)", text or "")
    return float(f"{m.group(1)}.{m.group(2)}") if m else None


def game_exe(folder):
    names = [n for n in listdir(folder) if n.lower().endswith(".exe")]
    for want in ("gamepro.exe", "game.exe"):
        for n in names:
            if n.lower() == want:
                return n
    others = [n for n in names if not n.lower().startswith(("config", "mtool", "editor", "uninst"))]
    return others[0] if others else ""


def layout_of(folder):
    """split：Data 裡分開的封包；top：整包 Data.wolf；loose：已經是資料夾。"""
    data = os.path.join(folder, "Data")
    if any(exists(data, p + ".wolf") for p in TEXT_PACKS):
        return "split"
    if exists(folder, "Data.wolf"):
        return "top"
    if exists(data, "BasicData", "Game.dat"):
        return "loose"
    return ""


def detect(folder):
    data = os.path.join(folder, "Data")
    if not (exists(folder, "Data.wolf") or any(n.lower().endswith(".wolf") for n in listdir(data))
            or exists(data, "BasicData")):
        return None
    exe = game_exe(folder)
    version = exe_version(os.path.join(folder, exe)) if exe else None
    return dict(exe=exe, version=version, pro="pro" in exe.lower())


def is_utf8(dat_path):
    """WOLF 3 的 UTF-8 資料在檔頭的魔術字裡有 'U'；Shift-JIS 的沒有。"""
    with open(dat_path, "rb") as f:
        head = f.read(16)
    return b"U" in head[:12] and b"OL" in head


# ---------------------------------------------------------------- 抽出、寫回文字

def _commands(obj):
    """WolfTL 的 JSON 裡所有指令（地圖事件的 list、公共事件的 commands 都會走到）。"""
    if isinstance(obj, dict):
        if "code" in obj and isinstance(obj.get("stringArgs"), list):
            yield obj
        for v in obj.values():
            yield from _commands(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _commands(v)


def _key_strings(docs):
    """被拿來比對或查找的字串（資料庫名稱、公共事件名稱、標籤、字串條件）：翻了遊戲會找不到東西。"""
    keys = set()
    for doc in docs:
        for c in _commands(doc):
            args, code = c["stringArgs"], c["code"]
            if code in (STRING_COND, SET_LABEL, JUMP_LABEL):
                keys.update(args)
            elif code == DATABASE:
                keys.update(args[1:])
            elif code == CALL_BY_NAME:
                keys.update(args[:1])
    return keys


def _text_slots(cmd, keys):
    """這個指令裡哪幾個 stringArgs 是要翻的文字。"""
    code, args = cmd["code"], cmd["stringArgs"]
    if code in (MESSAGE, CHOICES):
        return range(len(args))
    if code in (PICTURE, SET_STRING, CALL_EVENT):
        idx = range(len(args)) if code != PICTURE else range(min(1, len(args)))
    elif code == CALL_BY_NAME:
        idx = range(1, len(args))
    elif code == DATABASE:
        idx = range(min(1, len(args)))
    else:
        return ()
    return [i for i in idx if args[i] not in keys and not NOT_FILE.search(args[i])]


def _db_values(db):
    """資料庫每一格的字串值（不含資料名稱、欄位名稱：那些是查找用的名字）。"""
    for t in db.get("types", []):
        for item in t.get("data", []):
            for f in item.get("data", []):
                if isinstance(f.get("value"), str):
                    yield f


def _lines(text):
    return [p for p in LINE_SPLIT.split(text) if p and not LINE_SPLIT.fullmatch(p)]


def _wanted(line, src_lang):
    s = line.strip()
    return bool(s) and not FACE_TAG.match(s) and needs_translation(s, src_lang)


class Dump:
    """WolfTL 的 dump 資料夾：讀進來、找出要翻的字串、換成譯文、寫回去。"""

    def __init__(self, folder):
        self.folder = folder
        self.files = {p: read_json(p) for p in sorted(glob.glob(os.path.join(folder, "**", "*.json"), recursive=True))}
        self.game_json = os.path.join(folder, "Game.json")
        docs = [d for p, d in self.files.items() if p != self.game_json]
        self.keys = _key_strings(docs)
        game = self.files.get(self.game_json, {})
        self.keys.update(f for f in [game.get("MainFont", "")] + list(game.get("SubFonts") or []) if f)

    def _slots(self):
        """(容器, 索引) 清單：容器[索引] 是一段要翻的文字（可能多行）。"""
        for path, doc in self.files.items():
            if path == self.game_json:
                for k in GAME_TEXT_FIELDS:
                    if isinstance(doc.get(k), str):
                        yield doc, k
            elif os.sep + "db" + os.sep in path:
                for f in _db_values(doc):
                    if f["value"] not in self.keys and not NOT_FILE.search(f["value"]):
                        yield f, "value"
            else:
                for c in _commands(doc):
                    for i in _text_slots(c, self.keys):
                        yield c["stringArgs"], i

    def lines(self, src_lang="ja"):
        """要翻的每一行，去重、照出現順序（翻譯時前後文才連貫）。"""
        seen = {}
        for box, i in self._slots():
            for line in _lines(box[i]):
                s = line.strip()
                if _wanted(line, src_lang):
                    seen.setdefault(s, None)
        return list(seen)

    def apply(self, mapping, font=CHINESE_FONT, sjis=False):
        """把每一行換成譯文（保留原本的換行與行首空白），換字型，存回檔案。回傳換掉的行數。"""
        changed = 0

        def tr(text):
            nonlocal changed
            out = []
            for part in LINE_SPLIT.split(text):
                s = part.strip()
                t = mapping.get(s)
                if s and t and t != s:
                    out.append(part.replace(s, t, 1))
                    changed += 1
                else:
                    out.append(part)
            return "".join(out)

        game = self.files.get(self.game_json)
        for box, i in self._slots():
            if not (sjis and box is game):      # 視窗標題用的是系統字型，借來的編碼會變成亂碼
                box[i] = tr(box[i])
        if game is not None and font:
            if not any(c in game.get("MainFont", "").lower() for c in CHINESE_FONTS):
                game["MainFont"] = font
            game["SubFonts"] = [font if f else f for f in game.get("SubFonts") or []]
        for path, doc in self.files.items():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=4)
        return changed


def seed_from_mtool(folder, lines):
    """遊戲資料夾裡 MTool 的翻譯檔（逐行對得上的）先拿來用，不用再翻一次。"""
    want, found = set(lines), {}
    for _, pairs in mtool_maps(folder):
        for k, v in pairs.items():
            for src, dst in zip(_lines(k), _lines(v)) if k.count("\n") == v.count("\n") else [(k, v)]:
                if src.strip() in want:
                    found.setdefault(src.strip(), dst.strip())
    return found


# ---------------------------------------------------------------- 安裝、還原

def _run(tool, args, log, cwd=None):
    exe = download(TOOLS[tool], log)
    try:
        r = subprocess.run([exe, *args], capture_output=True, cwd=cwd, timeout=TOOL_TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise InstallError(f"{os.path.basename(exe)} 執行失敗：{e}") from e
    out = (r.stdout + r.stderr).decode("utf-8", "replace")
    if r.returncode != 0 or "Failed" in out or "[ERROR]" in out:
        tail = " ".join(out.split())[-200:]
        raise InstallError(f"{os.path.basename(exe)} 失敗（代碼 {r.returncode}）：{tail}")
    return out


def _work(root, *parts):
    return os.path.join(root, WORK, *parts)


def read_state(root):
    try:
        return read_json(_work(root, STATE_FILE))
    except (OSError, ValueError):
        return {}


def _write_state(root, **state):
    os.makedirs(_work(root), exist_ok=True)
    write_json_atomic(_work(root, STATE_FILE), state)


def _copy_text_files(src_data, dst_data):
    """BasicData、MapData 裡的資料檔（.dat .project .mps，含子資料夾）複製過去；圖片之類不用。"""
    for pack in TEXT_PACKS:
        for path in glob.glob(os.path.join(src_data, pack, "**", "*"), recursive=True):
            if os.path.isfile(path) and path.lower().endswith((".dat", ".project", ".mps")):
                dst = os.path.join(dst_data, os.path.relpath(path, src_data))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(path, dst)


def unpack(root, layout, log):
    """解開文字封包、原封包改名備份。回傳之後用來還原的資訊。"""
    data = os.path.join(root, "Data")
    if layout == "split":
        packs = [p for p in TEXT_PACKS if exists(data, p + ".wolf")]
        try:
            _run("unpack", ["-o", *[os.path.join(data, p + ".wolf") for p in packs]], log)
        except InstallError:
            for p in packs:  # 解到一半失敗：清掉殘留的資料夾，遊戲照舊讀封包
                shutil.rmtree(os.path.join(data, p), ignore_errors=True)
            raise
        for p in packs:
            if not os.path.isdir(os.path.join(data, p)):
                raise InstallError(f"{p}.wolf 解開後找不到資料夾")
            os.replace(os.path.join(data, p + ".wolf"), os.path.join(data, p + ".wolf" + BACKUP))
        return {"packs": packs}
    if layout == "top":
        if os.path.exists(data):
            raise InstallError("遊戲裡已經有 Data 資料夾，整包解開會跟它混在一起，請改用 MTool")
        pack = os.path.join(root, "Data.wolf")
        need = os.path.getsize(pack) * SPACE_FACTOR
        if shutil.disk_usage(root).free < need:
            raise InstallError(f"磁碟空間不夠：整包解開要 {need / 1e9:.1f} GB")
        log(f"整包解開 Data.wolf（{os.path.getsize(pack) / 1e9:.1f} GB），要一點時間…")
        try:
            _run("unpack", ["-o", pack], log)
        except InstallError:
            shutil.rmtree(data, ignore_errors=True)  # 解開前確認過沒有 Data：整個刪掉就是原狀
            raise
        if not exists(data, "BasicData"):
            shutil.rmtree(data, ignore_errors=True)
            raise InstallError("Data.wolf 解開後找不到 BasicData")
        os.replace(pack, pack + BACKUP)
        return {"top": True}
    return {}


def restore(root, layout, log=print):
    """回到安裝前：封包改回原名、刪掉解開的資料夾；資料夾版遊戲放回原檔。"""
    data = os.path.join(root, "Data")
    font = os.path.join(root, wolf_sjis.FONT_FILE)
    if os.path.exists(font):
        os.remove(font)
    if layout == "top" or exists(root, "Data.wolf" + BACKUP):
        if exists(root, "Data.wolf" + BACKUP):
            shutil.rmtree(data, ignore_errors=True)
            os.replace(os.path.join(root, "Data.wolf" + BACKUP), os.path.join(root, "Data.wolf"))
        return
    restored = False
    for p in TEXT_PACKS:
        bak = os.path.join(data, p + ".wolf" + BACKUP)
        if os.path.exists(bak):
            shutil.rmtree(os.path.join(data, p), ignore_errors=True)
            os.replace(bak, os.path.join(data, p + ".wolf"))
            restored = True
    if not restored and os.path.isdir(_work(root, "original")):
        _copy_text_files(_work(root, "original"), data)


def install(root, info, translate, log=print, src_lang="ja"):
    layout = layout_of(root)
    if not layout:
        raise InstallError("找不到 WOLF 的資料（Data.wolf 或 Data 資料夾）")
    os.makedirs(_work(root), exist_ok=True)
    unpack(root, layout, log)
    try:
        original = _work(root, "original")
        # 封包版每次都是剛解開的原檔（遊戲更新過也跟著更新）；資料夾版只在第一次留原檔，之後 Data 裡已是譯文
        if layout != "loose" or not os.path.isdir(original):
            shutil.rmtree(original, ignore_errors=True)
            _copy_text_files(os.path.join(root, "Data"), original)
        marker = os.path.join(original, "BasicData", "CommonEvent.dat")
        if not os.path.exists(marker):
            raise InstallError("解開的資料裡沒有 BasicData/CommonEvent.dat，可能是不支援的封裝方式")
        sjis = not is_utf8(marker)
        dump_root = _work(root, "dump")
        shutil.rmtree(dump_root, ignore_errors=True)
        log("抽出遊戲文字…")
        _run("wolftl", ["--create", original, dump_root], log)
        dump = Dump(os.path.join(dump_root, "dump"))
        lines = dump.lines(src_lang)
        out_path = _work(root, TRANSLATION_FILE)
        known = read_json(out_path) if os.path.exists(out_path) else {}
        seeded = {k: v for k, v in seed_from_mtool(root, lines).items() if k not in known}
        if seeded:
            known.update(seeded)
            write_json_atomic(out_path, known)
            log(f"沿用 MTool 翻譯檔：{len(seeded):,} 行")
        log(f"共 {len(lines):,} 行要翻")
        result = names.translate_consistently(out_path, [], lines, translate, log)
        if result.get("stopped"):
            raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
        mapping = read_json(out_path)
        if sjis:
            used = set()
            for path in dump.files:
                with open(path, encoding="utf-8") as f:
                    used.update(f.read())
            codes = wolf_sjis.borrow([mapping.get(s, s) for s in lines], used)
            wolf_sjis.make_font(wolf_sjis.system_font(), os.path.join(root, wolf_sjis.FONT_FILE), codes)
            table = str.maketrans(codes)
            mapping = {k: v.translate(table) for k, v in mapping.items()}
        changed = dump.apply(mapping, wolf_sjis.FAMILY if sjis else CHINESE_FONT, sjis)
        log("寫回遊戲資料…")
        _run("wolftl", ["--patch", original, dump_root], log)
        _copy_text_files(os.path.join(dump_root, "patched", "data"), os.path.join(root, "Data"))
    except BaseException:
        restore(root, layout, log)  # 任何一步失敗都回到原狀：遊戲照常能玩
        raise
    _write_state(root, installed=True, layout=layout)
    failed = f"，{result['failed']:,} 行翻譯失敗保留原文" if result.get("failed") else ""
    return f"已翻譯 {changed:,} 處文字{failed}"


class WolfAdapter(Adapter):
    id = "wolf"
    name = "WOLF RPG Editor"
    install_while_running = False   # 遊戲開著時封包被鎖住，改不了名
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        try:
            return detect(folder)
        except OSError:
            return None

    def describe(self, game):
        v = game.info.get("version")
        return f"WOLF RPG Editor{' Pro' if game.info.get('pro') else ''}{f' {v:g}' if v else ''}"

    def unsupported_reason(self, game):
        info = game.info
        v = info.get("version")
        if v and v < SJIS_FROM:
            return f"WOLF {v:g} 太舊，資料是 Shift-JIS，中文字存不進去。" + SJIS_HINT
        if info.get("pro") and v and v >= PRO_LIMIT:
            return f"WOLF Pro {v:g} 有防解包保護，改過的資料遊戲不讀。" + SJIS_HINT
        return None

    def is_installed(self, game):
        layout = read_state(game.root).get("layout")
        return bool(layout) and layout_of(game.root) in ("loose", "") and \
            not any(exists(game.root, "Data", p + ".wolf") for p in TEXT_PACKS)

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("WOLF 要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        reason = self.unsupported_reason(game)
        if reason:
            raise InstallError(reason)
        return install(game.root, game.info, translate, log)

    def can_uninstall(self, game):
        return bool(read_state(game.root).get("layout"))

    def uninstall(self, game, log=print):
        restore(game.root, read_state(game.root).get("layout", ""), log)
        try:
            os.remove(_work(game.root, STATE_FILE))
        except OSError:
            pass
        return "已還原成原版（譯文留在 _mtt_wolf，之後重新安裝不用重翻）"
