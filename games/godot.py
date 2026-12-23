"""Godot 4（獨立 .pck，或資料包塞在 exe 裡的單一 exe）：exe 旁邊放 override.cfg，用 autoload 載入 mtt_godot.gd 在執行期換成譯文。

- 不動遊戲的 .pck（目錄常常是加密的）。原文是安裝時開一次遊戲、由腳本讀出遊戲自己的日文翻譯檔取得。
- 只適用把文字放在 Godot 翻譯檔（.translation，Dialogic 之類都是）的遊戲；直接寫在場景裡的字，
  玩的時候會記到 mtt_seen.json，重新安裝時一起翻。
- override.cfg 裡是腳本的絕對路徑：遊戲資料夾搬家後要重新安裝（is_installed 會顯示沒裝）。
"""
import os
import shutil
import struct
import subprocess
import time

from runtime import resource_path
from translator import read_json

from . import names
from .base import Adapter, InstallError, listdir
from .rpgmaker_text import MAX_LINE
from translator.text import needs_translation

SCRIPT, OVERRIDE, BACKUP = "mtt_godot.gd", "override.cfg", ".mtt-backup"
STORE, DUMP, REQUEST, SEEN = "mtt_translation.json", "mtt_dump.json", "MTT_DUMP", "mtt_seen.json"
DUMP_TIMEOUT = 180


def _pck_major(path):
    """資料包的 Godot 大版本。獨立的 .pck 開頭就是 GDPC；塞在 exe 裡的，檔尾是 [大小 8 位元組][GDPC]。"""
    with open(path, "rb") as f:
        head = f.read(16)
        if head[:4] != b"GDPC":
            f.seek(-12, os.SEEK_END)
            size, magic = struct.unpack("<Q4s", f.read(12))
            if magic != b"GDPC" or size + 12 > f.tell():
                return None
            f.seek(-12 - size, os.SEEK_END)
            head = f.read(16)
    return struct.unpack("<I", head[8:12])[0] if head[:4] == b"GDPC" and len(head) == 16 else None


def _override_text(root):
    path = os.path.join(root, SCRIPT).replace("\\", "/")
    return f'[autoload]\n\nMttTranslate="*{path}"\n'


class GodotAdapter(Adapter):
    id, name = "godot4", "Godot 4"
    install_while_running = False
    needs_translator = True
    quick_install = False

    def detect(self, folder):
        for n in listdir(folder):
            if n.lower().endswith(".exe"):
                pck = os.path.join(folder, n[:-4] + ".pck")
                try:
                    if not os.path.isfile(pck):
                        pck = os.path.join(folder, n)
                    if _pck_major(pck) == 4:
                        return {"exe": os.path.join(folder, n), "pck": pck}
                except OSError:
                    continue
        return None

    def is_installed(self, game):
        try:
            with open(os.path.join(game.root, OVERRIDE), encoding="utf-8") as f:
                cfg = f.read()
            with open(os.path.join(game.root, SCRIPT), "rb") as a, open(resource_path(os.path.join("games", SCRIPT)), "rb") as b:
                same = a.read().replace(b"\r\n", b"\n") == b.read().replace(b"\r\n", b"\n")
        except OSError:
            return False
        return same and cfg == _override_text(game.root)

    def _write_override(self, root):
        path = os.path.join(root, OVERRIDE)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                ours = "MttTranslate=" in f.read()
            if not ours and not os.path.exists(path + BACKUP):
                shutil.copy2(path, path + BACKUP)
            elif not ours:
                raise InstallError("遊戲已經有 override.cfg，為了不弄壞遊戲，沒有安裝")
        shutil.copyfile(resource_path(os.path.join("games", SCRIPT)), os.path.join(root, SCRIPT))
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_override_text(root))

    def _dump(self, game, log):
        """開一次遊戲讓腳本讀出原文；腳本寫完會自己關掉遊戲。"""
        root = game.root
        out = os.path.join(root, DUMP)
        if os.path.exists(out):
            os.remove(out)
        log("開一次遊戲讀出原文（視窗會自己關掉）…")
        # 用環境變數叫腳本抽原文：安裝中途被關掉也不會留下東西，害遊戲每次一開就自己關掉
        proc = subprocess.Popen([game.info["exe"]], cwd=root, env={**os.environ, REQUEST: "1"})
        try:
            start = time.monotonic()
            while time.monotonic() - start < DUMP_TIMEOUT and not os.path.exists(out) and proc.poll() is None:
                time.sleep(1)
            time.sleep(1)
        finally:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        if not os.path.exists(out):
            raise InstallError("讀不到遊戲的原文（遊戲沒有用 Godot 翻譯檔，或開不起來）")
        try:
            return read_json(out)
        finally:
            os.remove(out)

    def install(self, game, log=print, translate=None):
        if translate is None:
            raise InstallError("Godot 遊戲要先翻好整個遊戲，請從遊戲翻譯中心安裝")
        root = game.root
        try:
            self._write_override(root)
            found = self._dump(game, log)
            seen = os.path.join(root, SEEN)
            if os.path.exists(seen):
                found += read_json(seen)
            lines = {}
            for s in found:
                for line in [s, *s.splitlines()] if "\n" in s else [s]:
                    line = line.strip()
                    if 2 <= len(line) <= MAX_LINE and needs_translation(line, "ja"):
                        lines.setdefault(line, None)
            lines = list(lines)
            if not lines:
                raise InstallError("遊戲的翻譯檔裡沒有日文（可能已經是中文版，或文字畫成圖片）")
            log(f"共 {len(lines):,} 行文字")
            result = names.translate_consistently(os.path.join(root, STORE), [], lines, translate, log)
            if result.get("stopped"):
                raise InstallError("翻譯中斷了；已翻好的存著，下次會接著翻")
        except (OSError, ValueError) as e:
            raise InstallError(f"寫入遊戲資料夾失敗（沒有權限或檔案被鎖住？）：{e}") from e
        mapping = read_json(os.path.join(root, STORE))
        done = sum(mapping.get(line, line) != line for line in lines)
        return f"已翻譯 {done:,} / {len(lines):,} 行"

    def can_uninstall(self, game):
        return os.path.exists(os.path.join(game.root, OVERRIDE))

    def uninstall(self, game, log=print):
        path = os.path.join(game.root, OVERRIDE)
        os.remove(path)
        if os.path.exists(path + BACKUP):
            os.replace(path + BACKUP, path)
        if os.path.exists(os.path.join(game.root, SCRIPT)):
            os.remove(os.path.join(game.root, SCRIPT))
        return f"已還原成原版（譯文留在 {STORE}，之後重新安裝不用重翻）"
