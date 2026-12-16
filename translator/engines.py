"""翻譯引擎。

三種引擎介面，翻譯流程依介面決定怎麼送：
- ChatEngine：一般 LLM。流程組提示詞（術語表、前文、JSON 格式），引擎只負責 complete(system, user)
- LineEngine：自帶固定提示格式的翻譯專用模型（Sakura）。流程給遮罩後的句子與術語，引擎回傳同樣行數的譯文
- MTEngine：機器翻譯，一次一句，沒有上下文（translate）

引擎只負責「送一次請求、把錯誤分類」；重試、退避、停止都由翻譯流程統一處理。
新增引擎：寫一個子類別、在 _FACTORIES 註冊建立方式、在 PROVIDERS 加一筆，介面會自動出現。
"""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .errors import FatalError, RateLimitError, RequestError, TransientError, TruncatedError


class Engine:
    def list_models(self):
        return []


class ChatEngine(Engine):
    def complete(self, system, user):
        raise NotImplementedError


class LineEngine(Engine):
    def translate_lines(self, texts, terms):
        """texts：遮罩後的句子；terms：這批用得到的術語。回傳同樣數量的譯文。"""
        raise NotImplementedError


class MTEngine(Engine):
    def translate(self, text):
        raise NotImplementedError

    def translate_many(self, texts):
        """一次翻多句（支援的服務一個請求送完，快很多）；回傳同樣數量的譯文。"""
        return [self.translate(t) for t in texts]


# ---------------------------------------------------------------- HTTP

def _retry_after(headers):
    try:
        return min(float(headers.get("Retry-After")), 120.0)
    except (TypeError, ValueError, AttributeError):
        return None


def http_json(url, data=None, headers=None, timeout=120, form=None):
    """送一次請求並回傳 JSON；把各種失敗分類成 FatalError / RateLimitError / RequestError / TransientError。
    form：改用表單送出（dict），給只收表單的端點用。"""
    if form is not None:
        body, ctype = urllib.parse.urlencode(form).encode("utf-8"), "application/x-www-form-urlencoded"
    else:
        body, ctype = (json.dumps(data).encode("utf-8") if data is not None else None), "application/json"
    hdrs = {"Content-Type": ctype, "User-Agent": "mtool-translate", **(headers or {})}
    try:
        req = urllib.request.Request(url, data=body, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300].strip()
        if detail.startswith("<"):  # 錯誤頁是 HTML（例如 Google 限流頁），整頁印出來沒意義
            detail = ""
        code = e.code
        if code in (401, 403):
            raise FatalError(f"金鑰無效或沒有權限（HTTP {code}）：{detail}") from e
        if code == 404:
            raise FatalError(f"找不到 API 端點或模型（HTTP 404），請檢查位址與模型名稱：{detail}") from e
        if code == 429:
            if "insufficient_quota" in detail:
                raise RateLimitError(f"帳戶額度已用完（HTTP 429），請儲值或換一組金鑰：{detail}") from e
            raise TransientError(f"請求太頻繁（HTTP 429）：{detail}",
                                 retry_after=_retry_after(e.headers), rate_limited=True) from e
        if code in (408, 409) or code >= 500:
            raise TransientError(f"伺服器暫時無法處理（HTTP {code}）：{detail}",
                                 retry_after=_retry_after(e.headers)) from e
        raise RequestError(f"請求被拒絕（HTTP {code}）：{detail}") from e
    except ValueError as e:  # unknown url type 等
        raise FatalError(f"API 位址格式不正確：{url}") from e
    except OSError as e:  # URLError、逾時、連線被拒
        reason = getattr(e, "reason", e)
        raise TransientError(f"連線失敗：{reason}") from e
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise TransientError(f"伺服器回應不是 JSON：{raw[:120]!r}") from e


def _check_base_url(base_url):
    base_url = (base_url or "").strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", base_url):
        raise FatalError("請填寫正確的 API 位址（http:// 或 https:// 開頭）")
    return base_url


def _require_model(model):
    if not model:
        raise FatalError("請填寫模型名稱（可按「取得模型清單」選擇）")


# ---------------------------------------------------------------- LLM

class OpenAICompatEngine(ChatEngine):
    """OpenAI 相容的 /chat/completions：OpenAI、Gemini、DeepSeek、LM Studio、llama.cpp、OpenRouter…"""

    def __init__(self, base_url, api_key="", model="", temperature=None, timeout=120):
        self.base = _check_base_url(base_url)
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.model, self.temperature, self.timeout = model, temperature, timeout

    def complete(self, system, user, **options):
        _require_model(self.model)
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
        data = {"model": self.model, "messages": msgs, **options}  # 沒有系統提示的模型（例如混元翻譯）不送 system
        if self.temperature is not None:
            data["temperature"] = self.temperature
        r = http_json(self.base + "/chat/completions", data, self.headers, self.timeout)
        try:
            choice = r["choices"][0]
            text = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise TransientError(f"回應格式不對：{str(r)[:200]}")
        if choice.get("finish_reason") == "length":
            raise TruncatedError("輸出超過模型長度上限被截斷")
        if choice.get("finish_reason") == "content_filter":
            raise RequestError("內容被服務的安全過濾擋下")
        return text

    def list_models(self):
        r = http_json(self.base + "/models", headers=self.headers, timeout=20)
        return sorted(m["id"] for m in r.get("data", []) if isinstance(m, dict) and "id" in m)


class OllamaEngine(ChatEngine):
    """Ollama 原生 API。用原生 API 才能設定上下文長度，否則預設長度會默默截掉提示詞。"""
    # ponytail: 固定上下文長度；每次請求改長度會讓 Ollama 重新載入模型，需要更長時再開放設定
    NUM_CTX = 8192

    def __init__(self, base_url, model="", temperature=None, timeout=300):
        base = _check_base_url(base_url)
        self.base = base[:-3] if base.endswith("/v1") else base  # 相容舊設定的 OpenAI 相容位址
        self.model, self.temperature, self.timeout = model, temperature, timeout

    def complete(self, system, user):
        _require_model(self.model)
        options = {"num_ctx": self.NUM_CTX}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        r = http_json(self.base + "/api/chat", {
            "model": self.model, "stream": False, "options": options,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }, timeout=self.timeout)
        if r.get("done_reason") == "length":
            raise TruncatedError("輸出超過模型長度上限被截斷")
        try:
            return r["message"]["content"] or ""
        except (KeyError, TypeError):
            raise TransientError(f"回應格式不對：{str(r)[:200]}")

    def list_models(self):
        r = http_json(self.base + "/api/tags", timeout=20)
        return sorted(m["name"] for m in r.get("models", []) if isinstance(m, dict) and "name" in m)


def to_traditional(text):
    """簡體轉繁體（台灣用語）。Sakura 只會輸出簡體。"""
    import opencc  # 只有用到 Sakura 才載入
    global _S2TW
    if _S2TW is None:
        _S2TW = opencc.OpenCC("s2twp")
    return _S2TW.convert(text)


_S2TW = None


class SakuraEngine(LineEngine):
    """
    Sakura 日翻中模型（llama.cpp server 的 OpenAI 相容端點）。
    Sakura 是用固定提示格式訓練的，不能套一般的 JSON 提示；一行一句送出、一行一句收回，輸出為簡體中文。
    style="galtransl"：Sakura-GalTransl v3 系列的提示格式。traditional=True：輸出轉成繁體（台灣用語）。
    """
    SYSTEM = ("你是一个轻小说翻译模型，可以流畅通顺地以日本轻小说的风格将日文翻译成简体中文，"
              "并联系上下文正确使用人称代词，不擅自添加原文中没有的代词。")
    SYSTEM_GALTRANSL = ("你是一个视觉小说翻译模型，可以通顺地使用给定的术语表以指定的风格将日文翻译成简体中文，"
                        "并联系上下文正确使用人称代词，注意不要混淆使役态和被动态的主语和宾语，"
                        "不要擅自添加原文中没有的特殊符号，也不要擅自增加或减少换行。")

    def __init__(self, base_url, api_key="", model="sakura", temperature=0.1, timeout=300, style="sakura",
                 traditional=False):
        self.chat = OpenAICompatEngine(base_url, api_key, model or "sakura", temperature, timeout)
        self.style, self.traditional = style, traditional

    def _request(self, lines, terms):
        text = "\n".join(lines)
        gpt_dict = "\n".join(f"{k}->{v}" for k, v in terms.items())
        if self.style == "galtransl":
            system = self.SYSTEM_GALTRANSL
            user = (f"参考以下术语表（可为空，格式为src->dst #备注）：\n{gpt_dict}\n"
                    f"根据以上术语表的对应关系和备注，结合历史剧情和上下文，将下面的文本从日文翻译成简体中文：\n{text}")
        elif terms:
            system = self.SYSTEM
            user = f"根据以下术语表（可以为空）：\n{gpt_dict}\n将下面的日文文本根据对应关系和备注翻译成中文：{text}"
        else:
            system, user = self.SYSTEM, f"将下面的日文文本翻译成中文：{text}"
        # 呻吟、拖長音會讓模型停不下來，一路寫到上下文滿：譯文不會比原文長多少，超過就截斷，
        # 壓低重複再試一次。平常不壓：控制碼的 [[ ]] 也算重複，會被弄丟
        limit = len(text) + 64
        try:
            reply = self.chat.complete(system, user, max_tokens=limit)
        except TruncatedError:
            reply = self.chat.complete(system, user, max_tokens=limit, frequency_penalty=0.5)
        reply = reply.strip("\n")
        if self.traditional:
            reply = to_traditional(reply)
        if len(lines) == 1:
            return [reply]
        out = reply.split("\n")
        if len(out) != len(lines):
            raise RequestError(f"Sakura 輸出 {len(out)} 行，原文 {len(lines)} 行，對不上")
        return out

    def translate_lines(self, texts, terms):
        out, group = [], []

        def flush():
            if group:
                out.extend(self._request(group, {k: v for k, v in terms.items() if any(k in g for g in group)}))
                group.clear()

        for t in texts:
            if "\n" in t:  # 多行的句子單獨送，才不會跟其他句子的行數混在一起
                flush()
                out.extend(self._request([t], {k: v for k, v in terms.items() if k in t}))
            else:
                group.append(t)
        flush()
        return out

    def list_models(self):
        return self.chat.list_models()


# 這幾個模型支援伺服器端 refusal fallback（被安全機制擋下時自動換模型重跑）
CLAUDE_FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


class ClaudeEngine(ChatEngine):
    def __init__(self, api_key="", model="claude-opus-5-5", base_url="", timeout=120):
        try:
            import anthropic
        except ImportError:
            raise FatalError("缺少 anthropic 套件，請在命令列執行：pip install anthropic")
        self.a = anthropic
        # 重試由翻譯流程統一處理（可被停止鍵中斷），所以 SDK 不自己重試
        self.client = anthropic.Anthropic(api_key=api_key or None, base_url=base_url or None,
                                          max_retries=0, timeout=timeout)
        self.model = model

    def _call(self, fn):
        a = self.a
        try:
            return fn()
        except (a.AuthenticationError, a.PermissionDeniedError) as e:
            raise FatalError(f"金鑰無效或沒有權限：{e.message}") from e
        except a.NotFoundError as e:
            raise FatalError(f"找不到模型或端點，請檢查模型名稱：{e.message}") from e
        except a.RateLimitError as e:
            raise TransientError(f"請求太頻繁：{e.message}",
                                 retry_after=_retry_after(e.response.headers), rate_limited=True) from e
        except a.BadRequestError as e:
            if "credit balance" in str(e.message).lower():
                raise RateLimitError(f"帳戶額度不足，請儲值後再續翻：{e.message}") from e
            raise RequestError(f"請求被拒絕：{e.message}") from e
        except a.APIStatusError as e:
            if e.status_code >= 500 or e.status_code in (408, 409):
                raise TransientError(f"伺服器暫時無法處理（HTTP {e.status_code}）：{e.message}") from e
            raise RequestError(f"請求被拒絕（HTTP {e.status_code}）：{e.message}") from e
        except a.APIConnectionError as e:
            raise TransientError(f"連線失敗：{e}") from e
        except a.AnthropicError as e:  # 例如找不到任何金鑰
            raise FatalError(f"Claude 設定錯誤：{e}") from e

    def complete(self, system, user):
        _require_model(self.model)
        kwargs = dict(model=self.model, max_tokens=16000, system=system,
                      messages=[{"role": "user", "content": user}])
        if self.model in CLAUDE_FALLBACK_MODELS:
            r = self._call(lambda: self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs))
        else:
            r = self._call(lambda: self.client.messages.create(**kwargs))
        if r.stop_reason == "refusal":
            raise RequestError("模型拒絕翻譯這段內容")
        if r.stop_reason == "max_tokens":
            raise TruncatedError("輸出超過長度上限被截斷")
        return "".join(b.text for b in r.content if b.type == "text")

    def list_models(self):
        return sorted(m.id for m in self._call(lambda: list(self.client.models.list())))


# ---------------------------------------------------------------- 機器翻譯

def _split_long(line, limit):
    """太長的一行在句號處切開；沒有句號就硬切。"""
    parts, buf = [], ""
    for piece in re.split(r"(?<=[。！？!?\.])", line):
        while len(piece) > limit:
            if buf:
                parts.append(buf)
                buf = ""
            parts.append(piece[:limit])
            piece = piece[limit:]
        if buf and len(buf) + len(piece) > limit:
            parts.append(buf)
            buf = ""
        buf += piece
    if buf:
        parts.append(buf)
    return parts


class HyMTEngine(LineEngine):
    """騰訊混元翻譯模型（Hy-MT2）：翻譯專用小模型，一句一個請求（靠伺服器同時處理多個請求加速），用官方提示格式。"""
    TARGET = {"zh-TW": "繁体中文", "zh-CN": "简体中文", "en": "英语", "ja": "日语", "ko": "韩语"}

    def __init__(self, base_url, tgt_lang="zh-TW", timeout=300):
        self.chat = OpenAICompatEngine(base_url, "", "hy-mt", 0.3, timeout)
        self.target = self.TARGET.get(tgt_lang, tgt_lang)

    def translate_lines(self, texts, terms):
        out = []
        for t in texts:
            refs = [f"{k} 翻译成 {v}" for k, v in terms.items() if k in t]
            head = "参考下面的翻译：\n" + "\n".join(refs) + "\n" if refs else ""
            out.append(self.chat.complete(
                None, f"{head}将以下文本翻译为{self.target}，注意只需要输出翻译后的结果，不要额外解释：\n\n{t}").strip())
        return out


class MyMemoryEngine(MTEngine):
    """MyMemory 公開免費 API。匿名每天約 5,000 字，填 Email 可提高到約 50,000 字。"""
    URL = "https://api.mymemory.translated.net/get"
    MAX_CHARS = 480  # 單次請求上限約 500 字

    def __init__(self, src_lang, tgt_lang, email="", timeout=30):
        self.pair, self.email, self.timeout = f"{src_lang}|{tgt_lang}", (email or "").strip(), timeout

    def _one(self, text):
        params = {"q": text, "langpair": self.pair}
        if self.email:
            params["de"] = self.email
        r = http_json(self.URL + "?" + urllib.parse.urlencode(params), timeout=self.timeout)
        status = str(r.get("responseStatus"))
        if r.get("quotaFinished") or status == "429":
            raise RateLimitError("MyMemory 今日免費額度已用完（填 Email 可提高額度，或明天再續翻）")
        if status != "200":
            raise RequestError(f"MyMemory：{r.get('responseDetails')}")
        return html.unescape(r["responseData"]["translatedText"])

    def translate(self, text):
        if len(text) <= self.MAX_CHARS:
            return self._one(text)
        out = []
        for line in text.split("\n"):
            if not line.strip():
                out.append(line)
            else:
                out.append("".join(self._one(p) for p in _split_long(line, self.MAX_CHARS)))
        return "\n".join(out)


class GoogleFreeEngine(MTEngine):
    """Google 翻譯網頁版的免費端點。非官方，量大或某些網路環境會被擋。"""
    URL = "https://translate.googleapis.com/translate_a/single"

    def __init__(self, src_lang, tgt_lang, timeout=30):
        self.sl, self.tl, self.timeout = src_lang or "auto", tgt_lang, timeout

    def translate(self, text):
        q = urllib.parse.urlencode({"client": "gtx", "sl": self.sl, "tl": self.tl, "dt": "t"})
        r = http_json(self.URL + "?" + q, timeout=self.timeout, form={"q": text})  # 用表單送：長文不會超過網址長度上限
        try:
            return "".join(seg[0] for seg in r[0] if seg and seg[0])
        except (TypeError, IndexError, KeyError):
            raise TransientError(f"Google 回應格式不對：{str(r)[:120]}")

    def translate_many(self, texts):
        """多句用換行接起來一次送（實測 100 句約 1.5 秒）；回來的行數對不上就拆半重送。"""
        if len(texts) == 1 or any("\n" in t for t in texts):
            return [self.translate(t) for t in texts]
        out = self.translate("\n".join(texts)).rstrip("\n").split("\n")
        if len(out) == len(texts):
            return out
        mid = len(texts) // 2
        return self.translate_many(texts[:mid]) + self.translate_many(texts[mid:])


class DeepLEngine(MTEngine):
    """DeepL 官方 API。免費版金鑰結尾是 :fx，走 api-free 網域；每月 50 萬字。"""
    LANG = {"ja": "JA", "en": "EN", "ko": "KO", "zh-TW": "ZH-HANT", "zh-CN": "ZH-HANS"}
    SOURCE = {"zh-TW": "ZH", "zh-CN": "ZH"}  # 來源語言不分繁簡

    def __init__(self, src_lang, tgt_lang, api_key="", timeout=30, url=""):
        if not api_key:
            raise FatalError("請填寫 DeepL 金鑰（在 DeepL 網站註冊 API Free 方案取得）")
        free = api_key.endswith(":fx")
        self.url = url or f"https://api{'-free' if free else ''}.deepl.com/v2/translate"
        self.key, self.timeout = api_key, timeout
        self.src = self.SOURCE.get(src_lang, self.LANG[src_lang])
        self.tgt = self.LANG[tgt_lang]

    def translate(self, text):
        return self.translate_many([text])[0]

    def translate_many(self, texts):  # 一次最多 50 句（DeepL 上限）；批次大小由服務設定控制
        try:
            r = http_json(self.url, {"text": list(texts), "source_lang": self.src, "target_lang": self.tgt},
                          {"Authorization": f"DeepL-Auth-Key {self.key}"}, self.timeout)
        except RequestError as e:
            if "HTTP 456" in str(e):
                raise RateLimitError("DeepL 本月免費額度已用完，下個月再續翻，或換用 Microsoft 翻譯") from e
            raise
        try:
            out = [t["text"] for t in r["translations"]]
        except (TypeError, IndexError, KeyError):
            raise TransientError(f"DeepL 回應格式不對：{str(r)[:120]}")
        if len(out) != len(texts):
            raise TransientError(f"DeepL 回傳 {len(out)} 句，送出 {len(texts)} 句")
        return out


class MicrosoftEngine(MTEngine):
    """Microsoft Translator（Azure AI Translator）。F0 免費方案每月 200 萬字；資源區域請選 Global。"""
    URL = "https://api.cognitive.microsofttranslator.com/translate"
    LANG = {"ja": "ja", "en": "en", "ko": "ko", "zh-TW": "zh-Hant", "zh-CN": "zh-Hans"}

    def __init__(self, src_lang, tgt_lang, api_key="", timeout=30):
        if not api_key:
            raise FatalError("請填寫 Microsoft Translator 金鑰（Azure 建立 Translator 資源、定價選 F0、區域選 Global）")
        self.key, self.timeout = api_key, timeout
        self.q = urllib.parse.urlencode({"api-version": "3.0", "from": self.LANG[src_lang],
                                         "to": self.LANG[tgt_lang]})

    def translate(self, text):
        return self.translate_many([text])[0]

    def translate_many(self, texts):
        r = http_json(f"{self.URL}?{self.q}", [{"Text": t} for t in texts],
                      {"Ocp-Apim-Subscription-Key": self.key}, self.timeout)
        try:
            out = [item["translations"][0]["text"] for item in r]
        except (TypeError, IndexError, KeyError):
            raise TransientError(f"Microsoft 回應格式不對：{str(r)[:120]}")
        if len(out) != len(texts):
            raise TransientError(f"Microsoft 回傳 {len(out)} 句，送出 {len(texts)} 句")
        return out


# ---------------------------------------------------------------- 服務清單（介面依這份資料產生）

CATEGORIES = ["翻譯 API", "雲端 API", "免費服務", "本地 AI", "本地 LLM"]
CATEGORY_HELP = {
    "翻譯 API": "DeepL、Microsoft 等專門的翻譯服務。每月有免費額度（要註冊拿金鑰），品質比免費服務穩定；沒有上下文能力。",
    "雲端 API": "OpenAI、Gemini、DeepSeek 等 AI。品質好，支援上下文與術語表；需要金鑰，多數依用量計費。",
    "免費服務": "不需金鑰。沒有上下文能力，量大會被限速，適合少量文本或先試試看。",
    "本地 AI": "日翻中專用的本地模型（Sakura），完全離線、不花錢，需要先在本機啟動 llama.cpp。",
    "本地 LLM": "Ollama、LM Studio 等本地通用模型，完全離線、不花錢、沒有額度，支援上下文與術語表；品質依模型而定。",
}


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    category: str
    kind: str                     # 對應 _FACTORIES 的鍵
    help: str                     # 介面上的說明（hover 與提示列）
    base_url: str = ""
    model: str = ""
    temperature: float = None
    workers: int = 1
    batch: int = 10
    timeout: int = 120
    key_label: str = "API Key"
    steps: tuple = ()             # 怎麼拿到金鑰／怎麼架好本地服務，一步一行
    link: str = ""                # 申請金鑰或下載軟體的網頁
    fields: frozenset = field(default=frozenset({"url", "key", "model"}))  # 介面要顯示哪些欄位

    @property
    def supports_terms_extraction(self):
        return self.kind in ("openai", "claude", "ollama")


_FACTORIES = {
    "openai": lambda p, url, key, model, src, tgt: OpenAICompatEngine(url, key, model, p.temperature, p.timeout),
    "ollama": lambda p, url, key, model, src, tgt: OllamaEngine(url, model, p.temperature, p.timeout),
    "sakura": lambda p, url, key, model, src, tgt: SakuraEngine(url, key, model, p.temperature, p.timeout),
    "claude": lambda p, url, key, model, src, tgt: ClaudeEngine(key, model, timeout=p.timeout),
    "mymemory": lambda p, url, key, model, src, tgt: MyMemoryEngine(src, tgt, key, p.timeout),
    "google": lambda p, url, key, model, src, tgt: GoogleFreeEngine(src, tgt, p.timeout),
    "deepl": lambda p, url, key, model, src, tgt: DeepLEngine(src, tgt, key, p.timeout),
    "microsoft": lambda p, url, key, model, src, tgt: MicrosoftEngine(src, tgt, key, p.timeout),
}

PROVIDERS = [
    Provider("deepl", "DeepL", "翻譯 API", "deepl",
             "專門的翻譯 API，日翻中品質在翻譯 API 裡最好，可直接輸出繁體。免費方案（API Free）每月 50 萬字，"
             "在 DeepL 網站註冊後取得金鑰（結尾是 :fx）。沒有上下文能力，術語以直接替換的方式套用。",
             workers=4, batch=50, timeout=60, fields=frozenset({"key"}),
             link="https://www.deepl.com/pro-api",
             steps=("打開申請網頁，選「DeepL API Free」（免費）註冊；要填信用卡驗證身分，免費方案不會扣款。",
                    "登入後到「帳戶」→「API 金鑰」頁面。",
                    "複製金鑰（結尾是 :fx）貼到 API Key 欄位，按「測試連線」。")),
    Provider("microsoft", "Microsoft 翻譯", "翻譯 API", "microsoft",
             "Azure AI Translator。免費方案（F0）每月 200 萬字，適合量大的遊戲。在 Azure 建立 Translator 資源，"
             "定價層選 F0、區域選 Global，再複製金鑰。沒有上下文能力。",
             workers=2, batch=100, timeout=60, fields=frozenset({"key"}),
             link="https://portal.azure.com/#create/Microsoft.CognitiveServicesTextTranslation",
             steps=("打開申請網頁，用 Microsoft 帳號登入 Azure；第一次要建立免費帳戶（要信用卡驗證身分）。",
                    "建立 Translator 資源：區域選「Global」、定價層選「F0」（免費，每月 200 萬字）。",
                    "建好後打開該資源的「金鑰和端點」，複製「金鑰 1」貼到 API Key 欄位，按「測試連線」。")),
    Provider("claude", "Claude（Anthropic）", "雲端 API", "claude",
             "Anthropic 官方 API，翻譯品質最好。大量翻譯可改用 claude-haiku-5-5 或 claude-sonnet-5-5 降低成本。"
             "金鑰留空會讀環境變數 ANTHROPIC_API_KEY。",
             model="claude-opus-5-5", workers=4, batch=25, fields=frozenset({"key", "model"}),
             link="https://console.anthropic.com/settings/keys",
             steps=("打開申請網頁，註冊並登入 Anthropic Console，先儲值。",
                    "按「Create Key」建立金鑰，複製貼到 API Key 欄位，按「測試連線」。")),
    Provider("openai", "OpenAI", "雲端 API", "openai",
             "OpenAI 官方 API。預設模型名稱可能過時，可按「取得模型清單」。",
             base_url="https://api.openai.com/v1", model="gpt-4.1-mini", workers=4, batch=25,
             link="https://platform.openai.com/api-keys",
             steps=("打開申請網頁，註冊並登入 OpenAI Platform，先在 Billing 儲值。",
                    "按「Create new secret key」，複製金鑰（sk- 開頭）貼到 API Key 欄位。",
                    "按「取得模型清單」選模型，再按「測試連線」。")),
    Provider("gemini", "Google Gemini", "雲端 API", "openai",
             "Gemini 的 OpenAI 相容端點，金鑰在 Google AI Studio 申請。",
             base_url="https://generativelanguage.googleapis.com/v1beta/openai", model="gemini-2.5-flash",
             workers=4, batch=25, link="https://aistudio.google.com/apikey",
             steps=("打開申請網頁，用 Google 帳號登入 Google AI Studio。",
                    "按「Create API key」，複製金鑰貼到 API Key 欄位，按「測試連線」。",
                    "免費方案有每分鐘、每天的次數上限；成人內容可能被安全過濾擋下（那幾句保留原文）。")),
    Provider("deepseek", "DeepSeek", "雲端 API", "openai",
             "DeepSeek 官方 API，價格便宜、中文品質不錯。",
             base_url="https://api.deepseek.com/v1", model="deepseek-chat", workers=4, batch=25,
             link="https://platform.deepseek.com/api_keys",
             steps=("打開申請網頁，註冊並登入 DeepSeek Platform，先儲值（翻一款遊戲通常不到台幣幾十元）。",
                    "按「創建 API key」，複製金鑰貼到 API Key 欄位，按「測試連線」。")),
    Provider("custom", "自訂（OpenAI 相容）", "雲端 API", "openai",
             "任何相容 OpenAI /chat/completions 的服務，例如 OpenRouter、自架代理。位址填到 /v1 為止。",
             base_url="https://", workers=2, batch=20, link="https://openrouter.ai/keys",
             steps=("以 OpenRouter 為例：打開申請網頁，註冊後按「Create Key」複製金鑰。",
                    "API 位址填 https://openrouter.ai/api/v1，金鑰貼到 API Key 欄位。",
                    "按「取得模型清單」選模型（名稱結尾是 :free 的免費，但有次數上限），再按「測試連線」。")),
    Provider("mymemory", "MyMemory", "免費服務", "mymemory",
             "免費、不需註冊。匿名每天約 5,000 字，填 Email 可提高到約 50,000 字。"
             "沒有上下文能力，術語以直接替換的方式套用。",
             key_label="Email（選填）", workers=2, batch=10, timeout=30, fields=frozenset({"key"}),
             steps=("不用申請，直接可以用。", "想提高每日額度：在 Email 欄位填你的信箱即可（不用註冊）。")),
    Provider("google", "Google 翻譯（非官方）", "免費服務", "google",
             "Google 翻譯網頁版的非官方端點，量大或某些網路環境會被擋（HTTP 429）。沒有上下文能力。",
             workers=8, batch=100, timeout=30, fields=frozenset(),
             steps=("不用申請，直接可以用。", "常出現「HTTP 429／500」或很慢時，改用 Microsoft 翻譯或本地 LLM。")),
    Provider("sakura", "Sakura（llama.cpp）", "本地 AI", "sakura",
             "日翻中專用模型，輸出為簡體中文。先用 llama.cpp 的 llama-server 載入 Sakura 模型再連線，金鑰留空。"
             "Sakura 有自己的提示格式，不使用前文參考與遊戲背景。",
             base_url="http://localhost:8080/v1", model="sakura", temperature=0.1, timeout=300,
             link="https://github.com/SakuraLLM/SakuraLLM",
             steps=("到 llama.cpp 的 GitHub Releases 下載 Windows 版（NVIDIA 選 cuda、AMD／Intel 選 vulkan）並解壓縮。",
                    "從申請網頁的說明下載 Sakura 的 .gguf 模型（顯示記憶體 8GB 選 7B、16GB 以上選 14B）。",
                    "在 llama.cpp 資料夾執行：llama-server -m 模型檔.gguf -ngl 999 -c 4096",
                    "視窗開著不要關，回來按「測試連線」。")),
    Provider("ollama", "Ollama", "本地 LLM", "ollama",
             "先安裝 Ollama 並下載模型（例如在命令列執行 ollama pull qwen2.5:14b），不需要金鑰。",
             base_url="http://localhost:11434", model="qwen2.5:14b", temperature=0.2, timeout=300,
             fields=frozenset({"url", "model"}), link="https://ollama.com/download",
             steps=("打開下載網頁，安裝 Ollama（裝好會自動在背景執行）。",
                    "開命令列執行：ollama pull qwen2.5:14b（顯示記憶體 8GB 以下改用 qwen2.5:7b）。",
                    "回來按「取得模型清單」選模型，再按「測試連線」。")),
    Provider("lmstudio", "LM Studio", "本地 LLM", "openai",
             "在 LM Studio 開啟 Local Server 並載入模型，金鑰留空；模型名稱可按「取得模型清單」。",
             base_url="http://localhost:1234/v1", temperature=0.2, timeout=300, link="https://lmstudio.ai",
             steps=("打開下載網頁，安裝 LM Studio（NVIDIA、AMD 顯示卡都能用）。",
                    "在 LM Studio 搜尋並下載模型，例如「Qwen3 14B」（顯示記憶體 8GB 以下選 7B／8B）。",
                    "左邊「Developer」頁面載入模型，打開「Start Server」（狀態顯示 Running）。",
                    "回來按「取得模型清單」選模型，金鑰留空，按「測試連線」。")),
]
PROVIDER_BY_ID = {p.id: p for p in PROVIDERS}


def make_engine(provider, base_url="", api_key="", model="", src_lang="ja", tgt_lang="zh-TW"):
    """依服務設定建立引擎。設定有誤時丟 FatalError。"""
    return _FACTORIES[provider.kind](provider, base_url, (api_key or "").strip(), (model or "").strip(),
                                     src_lang, tgt_lang)


def probe(engine, text, tgt_name):
    """實際翻一句，確認金鑰、位址、模型都正確；回傳譯文。失敗丟 TranslatorError。"""
    if isinstance(engine, ChatEngine):
        return engine.complete(f"把使用者的文字翻譯成{tgt_name}，只輸出譯文。", text).strip()
    if isinstance(engine, LineEngine):
        return engine.translate_lines([text], {})[0].strip()
    return engine.translate(text).strip()
