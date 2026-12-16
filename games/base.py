"""遊戲引擎轉接器的共用介面。

每種引擎一個 Adapter：detect 認出遊戲、is_installed 判斷翻譯有沒有裝好、install 裝上去。
新增引擎：繼承 Adapter、實作這三個方法，加進 games/__init__.py 的 ADAPTERS（越具體的放越前面）。
只能偵測、不能自動翻譯的引擎，把 supported 設成 False 並寫 hint，告訴使用者改用什麼。
"""
import os
import shutil
import urllib.request
from dataclasses import dataclass, field

from runtime import app_dir


class InstallError(Exception):
    """安裝失敗：訊息要能直接顯示給使用者看。"""


# 狀態：介面依這些值決定顏色與下一步提示
READY = "ready"                    # 翻譯已裝好，開遊戲就會翻
NEEDS_RESTART = "needs_restart"    # 剛裝好，要重開遊戲才生效
NOT_INSTALLED = "not_installed"    # 支援但還沒裝
UNSUPPORTED = "unsupported"        # 這個引擎不能自動翻譯


@dataclass
class Game:
    root: str                     # 遊戲資料夾
    adapter: "Adapter"
    info: dict = field(default_factory=dict)  # 轉接器自己的偵測結果（例如 Unity 版本、網頁資料夾位置）

    @property
    def name(self):
        return os.path.basename(self.root.rstrip("\\/"))

    @property
    def engine(self):
        return self.adapter.describe(self)


class Adapter:
    id = ""
    name = ""
    supported = True
    hint = ""          # 不支援時告訴使用者改用什麼；支援時可留空
    weak = False       # 特徵太常見：只在使用者設定的遊戲資料夾裡才採信

    def detect(self, folder):
        """folder 是候選的遊戲資料夾。是這種引擎就回傳 info dict，不是回傳 None。不能丟錯。"""
        raise NotImplementedError

    def describe(self, game):
        return self.name

    def is_installed(self, game):
        return False

    install_while_running = True   # False：遊戲開著時檔案被鎖住，要等遊戲關掉才裝
    needs_translator = False       # True：安裝時要先把整個遊戲翻好，install 會收到 translate=

    quick_install = True           # False：不先翻好整個遊戲就不能裝（譯文是直接寫進遊戲資料的）

    def install(self, game, log=print, translate=None):
        """裝好翻譯，回傳一行說明。失敗丟 InstallError。
        translate(原文清單, 譯文檔路徑, log) → Job.translate 的結果 dict；只有 needs_translator 的引擎會收到。"""
        raise InstallError(f"{self.name} 不支援自動安裝")

    def can_uninstall(self, game):
        return False

    def uninstall(self, game, log=print):
        """還原成安裝前的樣子，回傳一行說明。失敗丟 InstallError。"""
        raise InstallError(f"{self.name} 不支援還原")

    def unsupported_reason(self, game):
        """支援的引擎遇到特殊情況（例如 32 位元 IL2CPP）時回傳原因字串，否則 None。"""
        return None if self.supported else self.hint


def exists(folder, *parts):
    return os.path.exists(os.path.join(folder, *parts))


def listdir(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def cache_dir():
    """下載的套件與工具：放在程式旁邊，所有遊戲共用，只下載一次。"""
    return os.path.join(app_dir(), "downloads")


def download(url, log=print, size=0, folder=None):
    """下載到 cache_dir（已有就直接用），回傳檔案路徑。先寫 .part 再改名：下載到一半斷掉不會留下壞檔。
    size：預期大小（位元組），用來先檢查磁碟空間；大檔每 10% 回報一次進度。"""
    folder = folder or cache_dir()
    os.makedirs(folder, exist_ok=True)
    name = url.rsplit("/", 1)[1]
    path = os.path.join(folder, name)
    if os.path.exists(path):
        return path
    free = shutil.disk_usage(folder).free
    if size and free < size * 1.05:
        raise InstallError(f"磁碟空間不夠：{name} 要 {size / 1e9:.1f} GB，{folder} 只剩 {free / 1e9:.1f} GB")
    log(f"下載 {name}{f'（{size / 1e9:.1f} GB）' if size > 1e8 else ''}…")
    shown = [0]

    def progress(blocks, block_size, total):
        pct = blocks * block_size * 100 // total if total > 0 else 0
        if total > 1e8 and pct >= shown[0] + 10:
            shown[0] = pct - pct % 10
            log(f"  下載中 {min(pct, 100)}%")
    try:
        # 帶上名稱：builds.bepinex.dev 會擋 Python 預設的 User-Agent（403）
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mtool-translate"})) as r, \
                open(path + ".part", "wb") as f:
            total, blocks = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1 << 16):
                f.write(chunk)
                blocks += 1
                progress(blocks, 1 << 16, total)
    except OSError as e:
        raise InstallError(f"下載失敗，請檢查網路：{e}") from e
    os.replace(path + ".part", path)
    return path
