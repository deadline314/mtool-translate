"""TyranoScript：把劇本（.ks）和外掛（.js）裡的文字翻好、直接寫回遊戲，打開就是中文。

遊戲檔案有三種放法，都從原檔重做，不會拿譯文再翻一次：
- exe 或 package.nw 後面接著 zip：換掉 zip 裡的劇本；原檔改名成 *.mtt-backup。
- resources/app.asar：封包可能好幾 GB，只改檔案目錄，讓劇本改讀旁邊的 app.asar.unpacked；原目錄存成 app.asar.mtt-header。
- 一般資料夾：原檔留在 _mtt_tyrano/original。
譯文存在 _mtt_tyrano/translation.json，可直接編輯，中斷了下次接著翻。

不翻的字串：檔名、標籤、程式裡拿來比對或當索引的字（翻了劇情分支會走錯）。
"""
import json
import os
import re
import shutil
import struct
import zipfile
from collections import Counter

from translator import read_json, write_json_atomic
from translator.text import CODE_RE, needs_translation

from . import names
from .base import Adapter, InstallError, exists, listdir

WORK = "_mtt_tyrano"
BACKUP, HEADER = ".mtt-backup", ".mtt-header"
ENGINE_FILE = "tyrano/tyrano.js"
FONT = 'local("Microsoft JhengHei"),local("微軟正黑體"),local("MicrosoftJhengHeiRegular")'
KEEP_FONT = re.compile(r"DSEG|digital|icon|awesome|symbol|emoji|^(?:sans-serif|serif|monospace|cursive|inherit|initial)$", re.I)


# ---------------------------------------------------------------- 遊戲檔案的三種放法

class _Folder:
    def __init__(self, root, base):
        self.root, self.base, self.keep = root, base, os.path.join(root, WORK, "original")

    def names(self):
        for d, dirs, files in os.walk(self.base):
            dirs[:] = [x for x in dirs if x != WORK]
            for f in files:
                yield os.path.relpath(os.path.join(d, f), self.base).replace(os.sep, "/")

    def read(self, name):
        kept = os.path.join(self.keep, *name.split("/"))
        with open(kept if os.path.exists(kept) else os.path.join(self.base, *name.split("/")), "rb") as f:
            return f.read()

    def write(self, files):
        for name, data in files.items():
            path, kept = (os.path.join(b, *name.split("/")) for b in (self.base, self.keep))
            if not os.path.exists(kept):
                os.makedirs(os.path.dirname(kept), exist_ok=True)
                shutil.copy2(path, kept)
            with open(path, "wb") as f:
                f.write(data)

    def restore(self):
        for d, _, files in os.walk(self.keep):
            for f in files:
                kept = os.path.join(d, f)
                shutil.copy2(kept, os.path.join(self.base, os.path.relpath(kept, self.keep)))
        shutil.rmtree(self.keep, ignore_errors=True)

    def stamp(self):
        path = os.path.join(self.base, "data", "system", "Config.tjs")
        return [os.path.getsize(path), os.path.getmtime(path)] if os.path.exists(path) else []


class _Zip:
    def __init__(self, path):
        self.path, self.backup = path, path + BACKUP

    @property
    def source(self):
        return self.backup if os.path.exists(self.backup) else self.path

    def names(self):
        with zipfile.ZipFile(self.source) as z:
            return [i.filename for i in z.infolist() if not i.is_dir()]

    def read(self, name):
        with zipfile.ZipFile(self.source) as z:
            return z.read(name)

    def write(self, files):
        tmp = self.path + ".tmp"
        shutil.copy2(self.source, tmp)
        with zipfile.ZipFile(tmp, "a", zipfile.ZIP_DEFLATED) as z:
            for info in [i for i in z.filelist if i.filename in files]:      # 舊的從目錄拿掉，新的接在後面
                z.filelist.remove(info)
                z.NameToInfo.pop(info.filename, None)
            for name, data in files.items():
                z.writestr(name, data)
        if not os.path.exists(self.backup):
            os.replace(self.path, self.backup)
        os.replace(tmp, self.path)

    def restore(self):
        if os.path.exists(self.backup):
            os.replace(self.backup, self.path)

    def stamp(self):
        return [os.path.getsize(self.path), os.path.getmtime(self.path)]


class _Asar:
    def __init__(self, path):
        self.path, self.saved, self.loose = path, path + HEADER, path + ".unpacked"

    def _header(self):
        """(目錄的 JSON 位元組, 檔案內容的起點)。裝過翻譯時讀存起來的原目錄。"""
        with open(self.path, "rb") as f:
            _, size, _, length = struct.unpack("<4I", f.read(16))
            raw = f.read(length)
        if os.path.exists(self.saved):
            with open(self.saved, "rb") as f:
                raw = f.read()
            if len(raw) != length:
                raise InstallError("app.asar 跟備份的目錄對不上：遊戲更新過的話，先刪掉 app.asar" + HEADER)
        return raw, 8 + size

    @staticmethod
    def _walk(node, prefix=""):
        for name, child in node["files"].items():
            if "files" in child:
                yield from _Asar._walk(child, prefix + name + "/")
            else:
                yield prefix + name, child

    def _entries(self):
        raw, self._base = self._header()
        return dict(self._walk(json.loads(raw)))

    def names(self):
        self._files = self._entries()
        return list(self._files)

    def read(self, name):
        entry = (getattr(self, "_files", None) or self._entries())[name]
        if "offset" not in entry:
            with open(os.path.join(self.loose, *name.split("/")), "rb") as f:
                return f.read()
        with open(self.path, "rb") as f:
            f.seek(self._base + int(entry["offset"]))
            return f.read(entry["size"])

    def write(self, files):
        raw, _ = self._header()
        root = json.loads(raw)
        for name, entry in self._walk(root):
            if name in files:
                for k in ("offset", "integrity"):
                    entry.pop(k, None)
                entry.update(size=len(files[name]), unpacked=True)
        new = json.dumps(root, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(new) > len(raw):
            raise InstallError("app.asar 的目錄放不下，沒有改動遊戲")
        for name, data in files.items():
            path = os.path.join(self.loose, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        if not os.path.exists(self.saved):
            with open(self.saved, "wb") as f:
                f.write(raw)
        self._put(new.ljust(len(raw)))      # 補空白維持原長度：後面幾 GB 的內容不用搬

    def _put(self, raw):
        with open(self.path, "r+b") as f:
            f.seek(16)
            f.write(raw)

    def restore(self):
        if os.path.exists(self.saved):
            with open(self.saved, "rb") as f:
                raw = f.read()
            self._put(raw)
            for name, entry in self._walk(json.loads(raw)):
                if "offset" in entry:
                    try:
                        os.remove(os.path.join(self.loose, *name.split("/")))
                    except OSError:
                        pass
            os.remove(self.saved)

    def stamp(self):
        with open(self.path, "rb") as f:
            f.seek(16)
            head = f.read(1 << 20)
        return [os.path.getsize(self.path), head.count(b'"unpacked"')]


def open_game(root):
    """認出遊戲檔案放在哪裡；不是 TyranoScript 回傳 None。"""
    asar = os.path.join(root, "resources", "app.asar")
    if os.path.isfile(asar):
        try:
            with open(asar, "rb") as f:
                head = f.read(16 + struct.unpack("<4I", f.read(16))[3])
            return _Asar(asar) if b'"tyrano.js"' in head else None
        except struct.error:
            return None
    for base in (root, os.path.join(root, "resources", "app"), os.path.join(root, "www")):
        if exists(base, *ENGINE_FILE.split("/")) and exists(base, "data", "scenario"):
            return _Folder(root, base)
    if not any(exists(root, n) for n in ("nw.pak", "nw.dll", "ffmpegsumo.dll", "package.nw", "icudtl.dat")):
        return None
    for n in listdir(root):
        path = os.path.join(root, n)
        if n.lower().endswith((".exe", ".nw")) and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                if ENGINE_FILE in z.NameToInfo:
                    return _Zip(path)
    return None


# ---------------------------------------------------------------- 找出文字、換成譯文

BREAK = re.compile(r"(<br\s*/?>|\\r|\\n|\r?\n|,)", re.I)      # 半形逗號：程式拿來切清單的，翻成全形就切不開了
MARKUP = re.compile(r"<!--.*?-->|</?[A-Za-z][^<>]*>|\$\{(?:[^{}]|\{[^{}]*\})*\}|&[a-z]+;", re.S)
OWN_CODE = re.compile(r"\{mtt(\d+)\}")
PARAM = re.compile(r"""([\w-]+)(\s*=\s*)("[^"]*"|'[^']*'|`[^`]*`|[^\s"'`]+)""")
JS_PARAMS = {"exp", "cond", "preexp"}
TEXT_PARAM = re.compile(r"^(?:(?:\w*_)?text\d*|\w*Text\d*|jname|hint|subject|title|gotitle|label_\w+)$")
TEXT_PARAMS = {("title", "name"), ("chat_talk", "name"), ("edit", "initial"), ("glink", "situText1")}
INLINE = {"emb", "font", "resetfont", "graph", "ruby"}      # 夾在句子中間的標籤：跟句子一起翻
NOT_INLINE = {"r", "l", "p", "cm", "er", "ct", "s", "else", "endif", "endlink", "return", "endignore", "nolog", "endnolog"}
LOOKUP_CALL = re.compile(r"\.(?:indexOf|lastIndexOf|includes|match|split|replace|replaceAll|startsWith|endsWith|search|"
                         r"getItem|setItem|find|filter|is|hasClass|addClass|removeClass|getElementById|querySelector\w*)\(\s*$")
JS_TOKEN = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"
                      r"|(?<=[(,=:\[!&|?{};])\s*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/[gimsuy]*", re.S)
NOT_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|svg|bmp|ogg|m4a|mp3|wav|mp4|webm|ks|js|json|css|html?|ttf|otf|woff2?|csv|txt)$", re.I)


def _safe(text):
    """譯文放回標籤或程式字串裡：不能有引號、反斜線、中括號、換行。"""
    return text.translate(str.maketrans({'"': "”", "'": "’", "`": "’", "\\": "＼", "[": "【", "]": "】", "\n": "", "\r": "",
                                         "=": "＝"}))


class Script:
    """走過劇本與程式的每個字串。tr(原文) 回傳譯文或 None；keys 收集不能翻的字串。"""

    def __init__(self, tr=lambda s: None, keys=()):
        self.tr, self.keys, self.found_keys = tr, set(keys), set()

    # -------- 一段文字

    def piece(self, text):
        """一小段文字（沒有換行）：去掉頭尾的空白與標籤後查譯文。"""
        codes = []

        def hide(m):
            if CODE_RE.fullmatch(m.group()) and not needs_translation(m.group(), "ja"):
                return m.group()
            codes.append(m.group())
            return "{mtt%d}" % (len(codes) - 1)

        masked = MARKUP.sub(hide, text)
        edge = r"(?:\s|\[[^\[\]]*\]|</?[A-Za-z][^<>]*>|\{mtt\d+\})*"
        head = re.match(edge, masked).group()
        tail = re.search(edge + r"\Z", masked[len(head):]).group()
        core = masked[len(head):len(masked) - len(tail)]
        if not core or not needs_translation(core, "ja"):
            return text
        out = self.tr(core)
        if not out or out == core:
            return text
        out = re.sub(r"(?<=\])の(?=[^ぁ-ゖ]|$)", "的", out)       # [emb 名字]の[emb 東西]：模型常把夾在中間的の留著
        marks = lambda s: Counter(CODE_RE.findall(s))
        if marks(core) != marks(out):
            return text
        # 標籤照原樣，只清理標籤以外的字
        parts, last = [], 0
        for m in CODE_RE.finditer(out):
            parts += [_safe(out[last:m.start()]), m.group()]
            last = m.end()
        out = "".join(parts) + _safe(out[last:])
        return OWN_CODE.sub(lambda m: codes[int(m.group(1))], head + out + tail)

    def text(self, value):
        return "".join(p if i % 2 else self.piece(p) for i, p in enumerate(BREAK.split(value)))

    # -------- 程式

    def js(self, code):
        out, last = [], 0
        for m in JS_TOKEN.finditer(code):
            out.append(code[last:m.start()])
            last = m.end()
            out.append(self._literal(code, m))
        return "".join(out) + code[last:]

    def _literal(self, code, m):
        raw = m.group()
        if raw[0] not in "\"'`" or not needs_translation(raw, "ja"):
            return raw
        value, before, after = raw[1:-1], code[max(0, m.start() - 200):m.start()], code[m.end():m.end() + 20]
        if re.search(r"\bconsole\.\w+\([^;\n]*$", before) or re.search(r"sans-serif|Yu ?Gothic|Meiryo", value):
            return raw
        lookup = (re.search(r"[=!]==?\s*$|\bcase\s+$", before) or re.match(r"\s*[=!]==?", after)
                  or (re.search(r"[{,]\s*$", before) and re.match(r"\s*:", after))
                  or (re.search(r"[\w\])]\s*\[\s*$", before) and re.match(r"\s*\]", after)) or LOOKUP_CALL.search(before))
        # 比對「現在是誰在說話」：對話的 #名字 會翻，這裡跟著換成同一個譯名才對得上
        if lookup and not NOT_FILE.search(value) and "chara_name" in before[-40:] + after:
            lookup = None
        if lookup or NOT_FILE.search(value):
            self.found_keys.add(value)
            return raw
        return raw if value in self.keys else raw[0] + self.text(value) + raw[0]

    # -------- 標籤與劇本

    def tag(self, inner):
        start = len(inner) - len(inner.lstrip())
        name = (inner.split(None, 1) or [""])[0]

        def sub(m):
            key, eq, raw = m.groups()
            if not needs_translation(raw, "ja"):
                return m.group()
            quote = raw[0] if raw[0] in "\"'`" else ""
            value = raw[1:-1] if quote else raw
            if key in JS_PARAMS or value.startswith("&"):
                value = self.js(value)
            elif TEXT_PARAM.match(key) or (name, key) in TEXT_PARAMS:
                # 自訂標籤的參數可能被程式拿去比對；內建標籤的文字一定是顯示用的
                if value not in self.keys or (name, key) in (("glink", "text"), ("ptext", "text"), ("dialog", "text")):
                    value = self.text(value)
            else:
                self.found_keys.add(value)
            if not quote and " " in value:
                quote = '"'
            return key + eq + quote + value + quote
        return inner[:start + len(name)] + PARAM.sub(sub, inner[start + len(name):])

    @staticmethod
    def split(line):
        """劇本的一行切成文字與標籤：[(是不是標籤, 內容)]。引號裡的中括號不算。"""
        out, start, depth, quote = [], 0, 0, ""
        for i, c in enumerate(line):
            if not depth:
                if c == "[" and (i == 0 or line[i - 1] != "\\"):
                    if i > start:
                        out.append((False, line[start:i]))
                    start, depth, quote = i, 1, ""
            elif quote:
                quote = "" if c == quote else quote
            elif c in "\"'`":
                quote = c
            elif c in "[]":
                depth += 1 if c == "[" else -1
                if not depth:
                    out.append((True, line[start:i + 1]))
                    start = i + 1
        if start < len(line):
            out.append((bool(depth), line[start:]))
        return out

    def line(self, line):
        out, group = [], []

        def flush():
            """group：一句話和夾在裡面的標籤。標籤先換成短代號（巢狀的中括號翻譯端認不得）。"""
            while group and group[-1][0]:
                tail.insert(0, group.pop())
            if any(not t for t, _ in group):
                tags = [s for t, s in group if t]
                simple = all(CODE_RE.fullmatch(s) and not needs_translation(s, "ja") for s in tags)
                n = iter(range(len(tags)))
                key = "".join(s if not t or simple else "[mtt%d]" % next(n) for t, s in group)
                new = self.piece(key)
                if not simple:
                    new = re.sub(r"\[mtt(\d+)\]", lambda m: self._tag(tags[int(m.group(1))]), new)
                out.append(new)
            out.extend(self._tag(s) for _, s in tail)
            group.clear()
            tail.clear()

        tail = []
        for is_tag, s in self.split(line):
            name = re.match(r"\[?\s*([\w.]*)", s).group(1) if is_tag else ""
            if is_tag and not (name in INLINE or (s[1:-1].strip() == name and name not in NOT_INLINE)):
                flush()
                out.append(self._tag(s))
            elif is_tag and not group:
                out.append(self._tag(s))
            else:
                group.append((is_tag, s))
        flush()
        return "".join(out)

    def _tag(self, s):
        return "[" + self.tag(s[1:-1]) + "]" if s.startswith("[") and s.endswith("]") else s

    def ks(self, source):
        """整個 .ks 檔。行的分類照 TyranoScript 自己的 parseScenario。"""
        rows, out, comment, block = source.split("\n"), [], False, None
        i = 0
        while i < len(rows):
            row = rows[i]
            s = row.strip()
            lead = row[:len(row) - len(row.lstrip())]
            tail = row[len(row.rstrip()):]
            i += 1
            if s in ("/*", "*/"):
                comment = s == "/*"
            elif comment or not s or s[0] == ";":
                pass
            elif s[0] == "#":
                name, colon, face = s[1:].partition(":")
                if not name.startswith("&") and name.strip() not in self.keys:
                    row = lead + "#" + self.piece(name) + colon + face + tail
            elif s[0] == "*":
                pass
            elif s[0] == "@":
                row = lead + "@" + self.tag(s[1:]) + tail
                block = re.match(r"@\s*(iscript|html)\b", s)
            else:
                new = self.line(s)
                if new != s and new[0] in ";#*@_" and s[0] != new[0]:
                    new = "　" + new if new[0] == "_" else chr(ord(new[0]) + 0xFEE0) + new[1:]
                row = lead + new + tail
                block = re.search(r"\[\s*(iscript|html)\b[^\]]*\]\s*$", s)
            out.append(row)
            if block:
                end = "endscript" if block.group(1) == "iscript" else "endhtml"
                j = next((j for j in range(i, len(rows)) if end in rows[j]), len(rows))
                body = "\n".join(rows[i:j])
                if j > i:
                    out.append(self.js(body) if end == "endscript" else self.html(body))
                i, block = j, None
        return "\n".join(out)

    def html(self, source):
        """標籤之間的文字；註解、script、style 不動。"""
        rx = re.compile(r"(<!--.*?-->|<script\b.*?</script>|<style\b.*?</style>|<[^<>]*>)", re.S | re.I)
        return "".join(p if i % 2 or p.lstrip().startswith("//") else self.text(p) for i, p in enumerate(rx.split(source)))

    def file(self, name, source):
        if name.endswith(".ks"):
            return self.ks(source)
        if name.endswith(".js"):
            return self.js(source)
        return re.sub(r"(?m)^(;System\.title\s*=\s*)([^\r\n]*)", lambda m: m.group(1) + self.piece(m.group(2)), source)


def is_text_file(name):
    low = name.lower()
    return low.startswith("data/") and low.endswith((".ks", ".js")) and not low.endswith(".min.js") \
        or low in ("data/system/config.tjs", "tyrano/lang.js")


def key_strings(files, all_names):
    """不能翻的字串：程式裡拿來比對、當索引的，以及檔名的一部分。"""
    scan = Script()
    for name, source in files.items():
        scan.file(name, source)
    for source in files.values():
        scan.found_keys.update(re.findall(r"\[case\s+is\s*=\s*[\"']?([^\"'\]\s]+)", source))
    parts = {p for n in all_names for p in (*n.split("/"), os.path.splitext(n.rsplit("/", 1)[-1])[0]) if needs_translation(p, "ja")}
    return {k for k in scan.found_keys | parts if needs_translation(k, "ja")}


def collect(files, keys):
    """要翻的每一段，去重、照出現順序（前後文才連貫）。"""
    seen = {}
    walk = Script(lambda s: seen.setdefault(s, None), keys)
    for name, source in files.items():
        walk.file(name, source)
    return list(seen)


# 會拿來比對又會顯示的變數（[emb exp="f.名字"]、#&f.名字）：變數的值不動，只在畫到畫面的那一刻換成譯文，舊存檔照常能用
SHOW_SCRIPT = """<script id="mtt-show">(function(){var M=%s,has=Object.prototype.hasOwnProperty;
var t=setInterval(function(){var g=window.tyrano&&tyrano.plugin&&tyrano.plugin.kag&&tyrano.plugin.kag.tag;
if(!g||!g.emb||!g.chara_ptext)return;clearInterval(t);var emb=g.emb.start,who=g.chara_ptext.start;
g.emb.start=function(pm){var k=this.kag,f=k.embScript;k.embScript=function(){var v=f.apply(k,arguments);
return typeof v==="string"&&has.call(M,v)?M[v]:v};try{return emb.call(this,pm)}finally{k.embScript=f}};
g.chara_ptext.start=function(){var r=who.apply(this,arguments),a=$("."+this.kag.stat.chara_ptext),v=a.first().text();
if(has.call(M,v)){if(a.updatePText)a.updatePText(M[v]);else a.html(M[v])}return r}},20)})()</script>"""


def shown_keys(keys):
    return sorted(k for k in keys if len(k) <= 20 and not re.search(r"[/.\\<>{}$&\n]", k))


# ---------------------------------------------------------------- 字型

FACE = re.compile(r"@font-face\s*\{[^}]*\}", re.I)


def _family(block):
    m = re.search(r"font-family\s*:\s*[\"']?([^\"';}]+)", block, re.I)
    return m.group(1).strip() if m else ""


def font_css(source):
    """遊戲自帶的日文字型缺很多繁體字，同一行會混兩種字型：宣告的字型改成讀微軟正黑體。"""
    def sub(m):
        if not _family(m.group()) or KEEP_FONT.search(_family(m.group())):
            return m.group()
        return re.sub(r"src\s*:[^;}]*;?", "", m.group(), flags=re.I).replace("{", "{src:" + FONT + ";", 1)
    return FACE.sub(sub, source)


def font_families(sources):
    """樣式表與設定裡點名的系統字型（遊作ゴシック、メイリオ…），一樣換掉。"""
    found = {}
    for s in sources:
        for m in re.finditer(r"(?:font-family\s*:|;userFace\s*=)([^;}\r\n]+)", FACE.sub("", s), re.I):
            for f in m.group(1).split(","):
                f = f.replace("!important", "").strip(" \t\"'")
                if f and not KEEP_FONT.search(f) and not re.search(r"[<>{}\\@&]", f):
                    found.setdefault(f)
    return list(found)


# ---------------------------------------------------------------- 安裝

def _decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None         # 不是 UTF-8：不碰


def _state(root):
    try:
        return read_json(os.path.join(root, WORK, "state.json"))
    except (OSError, ValueError):
        return {}


def install(root, box, translate, log=print):
    all_names = sorted(box.names())
    files = {n: t for n in all_names if is_text_file(n) for t in [_decode(box.read(n))] if t is not None}
    keys = key_strings(files, all_names)
    lines = collect(files, keys)
    shown = shown_keys(keys)
    lines += [k for k in shown if k not in set(lines)]
    if not lines:
        raise InstallError("劇本裡找不到日文（可能已經是中文版）")
    os.makedirs(os.path.join(root, WORK), exist_ok=True)
    store = os.path.join(root, WORK, "translation.json")
    log(f"共 {len(lines):,} 段要翻")
    people = sorted({m.strip() for s in files.values() for m in re.findall(r"(?m)^\s*#([^:&\r\n]+)", s)
                     if needs_translation(m, "ja") and m.strip() not in keys})
    result = names.translate_consistently(store, people, lines, translate, log)
    if result.get("stopped"):
        raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
    mapping = read_json(store)
    write = Script(mapping.get, keys)
    new = {n: t for n, s in files.items() for t in [write.file(n, s)] if t != s}
    styles = {n: t for n in all_names if n.lower().endswith(".css") for t in [_decode(box.read(n))] if t is not None}
    new.update({n: t for n, s in styles.items() for t in [font_css(s)] if t != s})
    page = _decode(box.read("index.html")) if "index.html" in all_names else None
    if page and "</head>" in page:
        config = files.get("data/system/Config.tjs", "")
        rules = "".join('@font-face{font-family:"%s";src:%s}' % (f, FONT) for f in font_families([*styles.values(), config]))
        show = json.dumps({k: mapping[k] for k in shown if mapping.get(k, k) != k}, ensure_ascii=False).replace("</", "<\\/")
        new["index.html"] = page.replace("</head>", f'<style id="mtt-font">{rules}</style>{SHOW_SCRIPT % show}</head>', 1)
    log("寫回遊戲…")
    try:
        box.write({n: t.encode("utf-8") for n, t in new.items()})
    except OSError as e:
        raise InstallError(f"寫入遊戲失敗（遊戲開著或沒有權限？）：{e}") from e
    write_json_atomic(os.path.join(root, WORK, "state.json"), {"stamp": box.stamp()})
    done = sum(1 for s in lines if mapping.get(s, s) != s)
    return f"已翻譯 {done:,} / {len(lines):,} 段"


class TyranoAdapter(Adapter):
    id, name = "tyrano", "TyranoScript"
    install_while_running = False
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        try:
            box = open_game(folder)
        except (OSError, zipfile.BadZipFile):
            return None
        return {"box": box} if box else None

    def unsupported_reason(self, game):
        return None

    def is_installed(self, game):
        try:
            return bool(_state(game.root)) and _state(game.root).get("stamp") == game.info["box"].stamp()
        except OSError:
            return False

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("TyranoScript 要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        return install(game.root, game.info["box"], translate, log)

    def can_uninstall(self, game):
        return bool(_state(game.root))

    def uninstall(self, game, log=print):
        game.info["box"].restore()
        os.remove(os.path.join(game.root, WORK, "state.json"))
        return f"已還原成原版（譯文留在 {WORK}，之後重新安裝不用重翻）"
