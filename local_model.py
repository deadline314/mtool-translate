"""本地翻譯模型：第一次用時自動下載 llama.cpp（Vulkan 版，AMD／NVIDIA／Intel 顯卡都能用）與模型，背景啟動，用完關掉。

速度是在 RX 9070 XT（16GB）上實測的參考值；設定裡的「實測速度」會用你的電腦重新量。
"""
import atexit
import json
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass

from games.base import InstallError, cache_dir, download
from translator import FatalError, TranslatorError
from translator.engines import HyMTEngine, SakuraEngine

log = logging.getLogger(__name__)

LLAMA_URL = "https://github.com/ggml-org/llama.cpp/releases/download/b13171/llama-b13171-bin-win-vulkan-x64.zip"
PARALLEL = 32              # 伺服器同時處理幾個請求；翻譯時同樣開這麼多條（RX 9070 XT 實測：共用快取時 32 條比 16 條快三到五成）
CONTEXT_PER_SLOT = 1024    # 平均每條的長度。快取是共用的（-kvu），長的可以借用別條沒用到的
MAX_BATCH_CHARS = 500      # 一批原文的字數上限：原文＋譯文＋提示大致放得進 CONTEXT_PER_SLOT
START_TIMEOUT = 900        # 大模型第一次載入到顯示卡可能要一兩分鐘


@dataclass(frozen=True)
class LocalModel:
    id: str
    name: str
    url: str
    size: int              # 位元組，下載前檢查磁碟空間用
    kind: str              # sakura / hymt
    speed: int             # 參考速度（行／分鐘，RX 9070 XT）；0＝沒實測過
    note: str
    batch: int             # 一次送幾句


MODELS = [
    LocalModel("sakura-7b", "Sakura-GalTransl 7B（推薦）",
               "https://huggingface.co/SakuraLLM/Sakura-GalTransl-7B-v3.7/resolve/main/Sakura-Galtransl-7B-v3.7-IQ4_XS.gguf",
               4_250_296_192, "sakura", 850,
               "專門翻遊戲與視覺小說，語氣最自然、會保留「」。輸出簡體，自動轉成台灣用語繁體。顯示記憶體 8GB 以上。", 10),
    LocalModel("sakura-14b", "Sakura-GalTransl 14B（品質最好、較慢）",
               "https://huggingface.co/SakuraLLM/Sakura-GalTransl-14B-v3.8/resolve/main/Sakura-Galtransl-14B-v3.8-IQ4_XS.gguf",
               8_190_000_000, "sakura", 0,
               "7B 的大版本，用詞更準，速度約為 7B 的一半（估計）。顯示記憶體 12GB 以上。", 10),
    LocalModel("hy-mt2-1.8b", "騰訊混元 Hy-MT2 1.8B（最快、最小）",
               "https://huggingface.co/tencent/Hy-MT2-1.8B-GGUF/resolve/main/Hy-MT2-1.8B-Q6_K.gguf",
               1_474_785_120, "hymt", 1100,
               "翻譯專用小模型，直接輸出繁體。品質接近 Google，偶爾會拿掉「」。顯示記憶體 4GB 就夠。", 4),
    LocalModel("hy-mt2-7b", "騰訊混元 Hy-MT2 7B",
               "https://huggingface.co/unsloth/Hy-MT2-7B-GGUF/resolve/main/Hy-MT2-7B-Q4_K_M.gguf",
               4_620_000_000, "hymt", 0,
               "混元的大版本，國際評測（WMT25）日翻中與 GPT-4.1 同級；遊戲用語不如 Sakura。顯示記憶體 8GB 以上。", 4),
]
MODEL_BY_ID = {m.id: m for m in MODELS}


def speed_text(model, measured=None):
    """「約 850 行／分鐘，一款遊戲（1 萬行）約 12 分鐘」；measured 是這台電腦實測的值。"""
    v = measured or model.speed
    if not v:
        return "速度：尚未實測（按「實測速度」量一下）"
    src = "這台電腦實測" if measured else "RX 9070 XT 實測參考"
    return f"速度：約 {v:,} 行／分鐘（{src}），1 萬行約 {10000 / v:.0f} 分鐘"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalServer:
    """一次只跑一個模型；換模型就重開。執行緒安全。"""

    def __init__(self):
        self.proc, self.model, self.url = None, None, ""
        self._lock = threading.Lock()

    def _llama(self, root, log):
        folder = os.path.join(root, "llama-" + LLAMA_URL.split("/")[-2])
        exe = os.path.join(folder, "llama-server.exe")
        if not os.path.exists(exe):
            z = download(LLAMA_URL, log, size=60_000_000, folder=root)
            with zipfile.ZipFile(z) as f:
                f.extractall(folder)
        return exe

    def ensure(self, model, log=print, root=""):
        """確保模型的伺服器在跑，回傳 API 位址。root：llama.cpp 與模型放哪（空＝程式旁的 downloads）。
        失敗丟 FatalError（翻譯接力會換下一個）。"""
        root = root or cache_dir()
        with self._lock:
            if self.proc and self.proc.poll() is None and self.model == (model.id, root):
                return self.url
            self._stop()
            try:
                os.makedirs(root, exist_ok=True)
                exe = self._llama(root, log)
                gguf = download(model.url, log, size=model.size, folder=os.path.join(root, "models"))
            except OSError as e:  # 資料夾建不起來（磁碟不存在、沒權限）
                raise FatalError(f"本地模型存放位置不能用：{root}（{e}）") from e
            except InstallError as e:
                raise FatalError(str(e)) from e
            port = _free_port()
            log(f"啟動本地模型：{model.name}…")
            self.proc = subprocess.Popen(
                [exe, "-m", gguf, "-ngl", "999", "-np", str(PARALLEL), "-c", str(CONTEXT_PER_SLOT * PARALLEL),
                 "-lm", "none",        # 不把模型檔映射進主記憶體：記憶體吃緊時映射會卡在載入好幾分鐘
                 "-kvu", "-cram", "0", "-ub", "1024",   # 各條共用一塊快取、不把用完的快取搬回主記憶體：實測快四成
                 "--host", "127.0.0.1", "--port", str(port)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.model, self.url = (model.id, root), f"http://127.0.0.1:{port}"
            end = time.monotonic() + START_TIMEOUT
            while time.monotonic() < end:
                if self.proc.poll() is not None:
                    self._stop()
                    raise FatalError("本地模型啟動失敗（可能是顯示記憶體不夠，換小一點的模型）")
                try:
                    with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                        if json.load(r).get("status") == "ok":
                            return self.url
                except (OSError, ValueError):
                    pass
                time.sleep(0.5)
            self._stop()
            raise FatalError(f"本地模型 {START_TIMEOUT} 秒內沒有啟動完成")

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.model, self.url = None, None, ""

    def stop(self):
        with self._lock:
            self._stop()


SERVER = LocalServer()
atexit.register(SERVER.stop)  # 程式結束時一定關掉，不留在背景吃顯示記憶體


def make_engine(model, tgt_lang, log=print, root=""):
    """啟動（必要時先下載到 root）模型，回傳翻譯引擎。"""
    base = SERVER.ensure(model, log, root) + "/v1"
    if model.kind == "sakura":
        return SakuraEngine(base, model="sakura", temperature=0.3, style="galtransl",
                            traditional=tgt_lang == "zh-TW")
    return HyMTEngine(base, tgt_lang)


SAMPLE = ["「おはよう！今日もいい天気だね」", "そんなに慌てなくても大丈夫だよ。", "この剣は伝説の勇者が使っていたものだ。",
          "「ちょっと待って……まだ準備ができてないの！」", "宿屋に泊まりますか？", "ダンジョンの奥から不気味な声が聞こえる。",
          "「ふふっ、やっと会えたね」", "お金が足りません。"] * 6


def measure(model, tgt_lang="zh-TW", log=print, root=""):
    """用這台電腦實測速度（行／分鐘）。第一次會先下載模型。"""
    from concurrent.futures import ThreadPoolExecutor
    eng = make_engine(model, tgt_lang, log, root)
    batches = [SAMPLE[i:i + model.batch] for i in range(0, len(SAMPLE), model.batch)]
    eng.translate_lines(SAMPLE[:1], {})  # 暖機：第一句比較慢，不算進去
    t = time.monotonic()
    try:
        with ThreadPoolExecutor(PARALLEL) as pool:
            list(pool.map(lambda b: eng.translate_lines(b, {}), batches))
    except TranslatorError as e:
        raise FatalError(f"實測失敗：{e}") from e
    return round(len(SAMPLE) / (time.monotonic() - t) * 60)
