"""遊戲即時翻譯伺服器：XUnity.AutoTranslator（Unity）與 mtt_translate.js（RPG Maker MV/MZ）都把句子送到這裡。

翻譯服務、金鑰、語言、遊戲背景都沿用翻譯器介面存下的設定（settings.json）；設定的服務不能用時自動改用 Google 翻譯。
協定：GET /translate?text=…[&wait=秒]，回傳純文字譯文。
- 200 譯文；502 翻譯失敗（XUnity 會改用備援服務）；504 超過 wait 還沒翻好（背景繼續翻，翻好進快取，下次直接回）。
- 只聽 127.0.0.1，不對區網開放。
"""
import collections
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from translator import FatalError, PROVIDER_BY_ID, Job, JobConfig, TranslatorError, make_engine, read_json

log = logging.getLogger(__name__)
DEFAULT_PORT = 6000
MAX_TEXT = 5000          # 單句上限，擋掉異常請求
CACHE_SIZE = 5000        # 記憶體裡最多記幾句（遊戲端自己也會存檔，這裡只是避免重送）
WORKERS = 4              # 同時送翻譯服務的請求數


def _config(s, workers, batch):
    return JobConfig(src_lang=s["src_lang"], tgt_lang=s["tgt_lang"], context_lines=s["context_lines"],
                     background=s["background"], retries=1, workers=workers, batch_size=batch)


def _glossary(s):
    gp = os.path.splitext(s["input"])[0] + ".glossary.json" if s["input"] else ""
    if gp and os.path.exists(gp):
        try:
            return read_json(gp)
        except (OSError, ValueError):
            pass
    return {}


def job_for(settings, provider_id):
    """某個服務的翻譯工作（不測試連線）；設定不完整丟 TranslatorError。併發與批次用翻譯器裡的設定。"""
    s, p = settings, PROVIDER_BY_ID[provider_id]
    f = s["per_provider"].get(p.id, {})
    engine = make_engine(p, f.get("base_url") or p.base_url, f.get("api_key", ""), f.get("model") or p.model,
                         s["src_lang"], s["tgt_lang"])
    return Job(engine, _config(s, f.get("workers", p.workers), f.get("batch", p.batch)), _glossary(s))


def build_job(settings, on_log=print):
    """依介面設定建立翻譯工作；設定的服務測試失敗就退回 Google 免費翻譯。回傳 (job, 服務名稱)。"""
    p = PROVIDER_BY_ID[settings["provider"]]
    if p.id != "google":
        try:
            job = job_for(settings, p.id)
            if not job.translate_texts(["こんにちは"]).out:
                raise TranslatorError("測試翻譯沒有回傳結果")
            return job, p.name
        except TranslatorError as e:
            on_log(f"「{p.name}」無法使用（{e}），改用 Google 翻譯。")
    return job_for(settings, "google"), PROVIDER_BY_ID["google"].name


FREE_ORDER = ("deepl", "microsoft", "google")  # 自動接力的順序：有填金鑰的才用；Google 不用金鑰


def chain_steps(settings, on_log=print):
    """[(服務名稱, 建立工作的函式)]，照順序試。本地模型放最後，用到才下載、啟動。"""
    s = settings
    ids = [s["provider"]]
    if s["auto_chain"]:
        ids += [pid for pid in FREE_ORDER if pid == "google" or s["per_provider"].get(pid, {}).get("api_key")]
    steps = [(PROVIDER_BY_ID[i].name, lambda i=i: job_for(s, i)) for i in dict.fromkeys(ids)]
    import local_model  # 延後載入：沒用本地模型就不碰它
    m = local_model.MODEL_BY_ID.get(s["local_model"]) if s["auto_chain"] or s["local_only"] else None
    if s["local_only"]:
        steps = []              # 沒選模型就沒有服務可用：寧可報錯，也不偷偷送到線上
    if m:
        steps.append((m.name, lambda: Job(local_model.make_engine(m, s["tgt_lang"], on_log, s["model_dir"]),
                                          replace(_config(s, local_model.PARALLEL, m.batch),
                                                  max_batch_chars=local_model.MAX_BATCH_CHARS), _glossary(s))))
    return steps


def stop_local():
    """關掉本地模型，釋放顯示記憶體；沒用過就什麼都不做。"""
    if "local_model" in sys.modules:
        sys.modules["local_model"].SERVER.stop()


def translate_with_fallback(settings, entries, out_path, on_log=print, on_start=None, on_end=None, glossary=None,
                            keep_local=False):
    """整批翻譯（WOLF 安裝用）：照 chain_steps 順序接力。
    額度用完、被擋、金鑰失效 → 換下一個接著翻（已翻好的存在 out_path，不重翻）；
    有沒翻成的行（例如控制碼被弄丟）也交給下一個重翻。on_start/on_end(job)：讓呼叫端登記，關閉時能停下。glossary：這款遊戲的人名譯名。
    keep_local：本地模型翻完不關（連續翻很多款時省下重新載入的時間），由呼叫端關。"""
    try:
        result = _run_chain(chain_steps(settings, on_log), entries, out_path, on_log, on_start, on_end, glossary or {})
        return {**result, "local_only": settings["local_only"]}
    finally:
        if not keep_local:
            stop_local()


def _is_local(name):
    lm = sys.modules.get("local_model")
    return bool(lm) and any(m.name == name for m in lm.MODEL_BY_ID.values())


def _run_chain(steps, entries, out_path, on_log, on_start, on_end, glossary):
    result, last_err = None, None
    for name, make in steps:
        for retried in (False, True):
            try:
                job = make()
            except TranslatorError as e:
                on_log(f"略過 {name}：{e}")
                last_err = e
                break
            job.on_log = on_log
            job.glossary = {**glossary, **job.glossary}  # 使用者自己的術語表優先
            if on_start:
                on_start(job)
            on_log(f"使用 {name} 翻譯")
            try:
                result = job.translate(entries, out_path)
            except FatalError as e:
                if not retried and _is_local(name):
                    # 顯示卡驅動重置（Vulkan DeviceLost）後伺服器還活著、卻每個請求都 500：重開再試一次
                    on_log(f"{name} 出錯（{e}），重開本地模型再試一次")
                    stop_local()
                    continue
                on_log(f"{name} 無法繼續（{e}），換下一個")
                last_err = e
                break
            finally:
                if on_end:
                    on_end(job)
            if result["stopped"] or not result["failed"]:
                return result
            on_log(f"{name}：{result['failed']:,} 行沒翻成，交給下一個重翻")
            break
    if result is not None:
        return result
    raise last_err or FatalError("沒有可用的翻譯服務")


@dataclass
class Stats:
    translated: int = 0   # 實際送翻譯服務並成功
    cached: int = 0       # 快取直接回
    failed: int = 0


class TranslationService:
    """執行緒安全：快取、同一句只送一次、前文參考、統計。job 可以在執行中換掉（重新載入設定）。"""

    def __init__(self, job, name="", on_log=None):
        self.job, self.name = job, name
        self.on_log = on_log or (lambda m: None)
        self.stats = Stats()
        self._cache = collections.OrderedDict()
        self._pending = {}
        self._recent = collections.deque(maxlen=job.cfg.context_lines)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="translate")

    def set_job(self, job, name):
        with self._lock:
            self.job, self.name = job, name
            self._cache.clear()  # 換服務或語言：舊譯文不再適用
            self._recent = collections.deque(maxlen=job.cfg.context_lines)

    def translate(self, text, wait=None):
        """回傳譯文；翻譯失敗回傳 None；超過 wait 秒丟 TimeoutError（背景繼續翻）。"""
        with self._lock:
            hit = self._cache.get(text)
            if hit is not None:
                self._cache.move_to_end(text)
                self.stats.cached += 1
                return hit
            fut = self._pending.get(text)
            if fut is None:
                fut = self._pending[text] = self._pool.submit(self._work, text, self.job)
        try:
            return fut.result(timeout=wait)
        except FutureTimeout:
            raise TimeoutError from None

    def _work(self, text, job):
        try:
            with self._lock:
                ctx = list(self._recent)
            try:
                res = job.translate_texts([text], ctx)
                out, why = res.out.get(text), res.failed.get(text) or res.error
            except TranslatorError as e:  # 例如額度用完：這句交給遊戲端的備援
                out, why = None, e
            with self._lock:
                if out is None:
                    self.stats.failed += 1
                else:
                    self.stats.translated += 1
                    self._recent.append((text, out))
                    if job is self.job:  # 翻譯途中換了服務就不進快取
                        self._cache[text] = out
                        while len(self._cache) > CACHE_SIZE:
                            self._cache.popitem(last=False)
            self.on_log(f"失敗：{text[:30]} ｜ {why}" if out is None else f"{text[:40]} → {out[:40]}".replace("\n", " "))
            return out
        except Exception:  # 程式錯誤也不能讓請求卡住
            log.exception("translate crashed")
            with self._lock:
                self.stats.failed += 1
            return None
        finally:
            with self._lock:
                self._pending.pop(text, None)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


def make_server(service, port=DEFAULT_PORT):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            text = (q.get("text") or [""])[0]
            if url.path != "/translate" or not text:
                return self._reply(404, "用法：/translate?text=…")
            if len(text) > MAX_TEXT:
                return self._reply(413, "text too long")
            try:
                wait = min(max(float((q.get("wait") or ["0"])[0]), 0.5), 60) if q.get("wait") else None
            except ValueError:
                wait = None
            try:
                out = service.translate(text, wait)
            except TimeoutError:
                return self._reply(504, "still translating")
            if out is None:
                return self._reply(502, "translation failed")
            self._reply(200, out)

        def _reply(self, code, body):
            data = body.encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")  # RPG Maker 的網頁環境要有這個才讀得到回應
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # 遊戲已經關掉、連線斷了
                pass

        def log_message(self, *args):  # 不要 http.server 自己的存取記錄
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    return srv
