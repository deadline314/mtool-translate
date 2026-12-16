"""介面設定的讀寫與舊版設定轉換。設定檔壞掉或欄位不合法時回到預設值，不會讓程式打不開。"""
import logging
import os

from translator import LANGS, PROVIDER_BY_ID, read_json, write_json_atomic

log = logging.getLogger(__name__)

VERSION = 3
DEFAULTS = {
    "version": VERSION,
    "provider": "google",  # 不用金鑰、裝好就能翻
    "per_provider": {},
    "src_lang": "ja",
    "tgt_lang": "zh-TW",
    "context_lines": 5,
    "background": "",
    "input": "",
    "output": "",
    "guide_seen": False,
    "game_dirs": [],        # 遊戲翻譯中心：放遊戲的資料夾
    "auto_install": True,   # 遊戲翻譯中心：偵測到支援的遊戲就自動裝翻譯
    "auto_chain": True,     # 遊戲翻譯中心：免費服務優先，額度用完或被擋自動換下一個，最後用本地模型
    "local_only": False,    # 整批翻譯只用本地模型，不送任何線上服務（要先選 local_model）
    "local_model": "",      # 本地模型（local_model.MODELS 的 id）；空字串＝不用本地模型
    "local_speed": {},      # 各本地模型實測的速度（行／分鐘）
    "model_dir": "",        # 本地模型與 llama.cpp 放哪；空字串＝程式旁的 downloads（模型好幾 GB，C 槽不夠可以換）
}
# 第 2 版以前翻譯器會把機翻服務的舊預設（2 條並行、每批 10 句）存進設定；改成一次送多句後要清掉，才會用新預設
_OLD_MT_DEFAULTS = {"google": (2, 10), "deepl": (2, 10), "microsoft": (2, 10)}

# 第 1 版以服務的顯示名稱存設定
_V1_NAMES = {
    "Claude（Anthropic）": "claude", "OpenAI": "openai", "Google Gemini": "gemini", "DeepSeek": "deepseek",
    "自訂（OpenAI 相容）": "custom", "MyMemory": "mymemory", "Google 翻譯（非官方）": "google",
    "Sakura / llama.cpp": "sakura", "Ollama": "ollama", "LM Studio": "lmstudio",
}


def _migrate(raw):
    if raw.get("version", 1) == 2:
        raw = dict(raw, version=VERSION)
        for pid, (w, b) in _OLD_MT_DEFAULTS.items():
            f = (raw.get("per_provider") or {}).get(pid)
            if isinstance(f, dict) and (f.get("workers"), f.get("batch")) == (w, b):
                raw["per_provider"][pid] = {k: v for k, v in f.items() if k not in ("workers", "batch")}
    if raw.get("version", 1) >= VERSION:
        return raw
    out = {k: v for k, v in raw.items() if k in DEFAULTS}
    out["provider"] = _V1_NAMES.get(raw.get("preset"), DEFAULTS["provider"])
    out["per_provider"] = {_V1_NAMES[n]: v for n, v in (raw.get("per_preset") or {}).items() if n in _V1_NAMES}
    out["guide_seen"] = True  # 舊使用者已經用過了
    out["version"] = VERSION
    return out


def _sanitize(s):
    out = {k: type(v)(v) if isinstance(v, (list, dict)) else v for k, v in DEFAULTS.items()}  # 複製，不能共用預設值
    for k, default in DEFAULTS.items():
        if isinstance(s.get(k), type(default)):
            out[k] = s[k]
    out["game_dirs"] = [d for d in out["game_dirs"] if isinstance(d, str) and d]
    if out["provider"] not in PROVIDER_BY_ID:
        out["provider"] = DEFAULTS["provider"]
    if out["src_lang"] not in LANGS:
        out["src_lang"] = DEFAULTS["src_lang"]
    if out["tgt_lang"] not in LANGS:
        out["tgt_lang"] = DEFAULTS["tgt_lang"]
    out["per_provider"] = {k: v for k, v in out["per_provider"].items()
                           if k in PROVIDER_BY_ID and isinstance(v, dict)}
    out["local_speed"] = {k: v for k, v in out["local_speed"].items() if isinstance(v, int) and v > 0}
    return out


def load_settings(path):
    if not os.path.exists(path):
        return _sanitize({})
    try:
        raw = read_json(path)
        if not isinstance(raw, dict):
            raise ValueError("不是 JSON 物件")
        return _sanitize(_migrate(raw))
    except (OSError, ValueError) as e:
        log.warning("settings unreadable, using defaults: %s", e)
        return _sanitize({})


def save_settings(path, data):
    write_json_atomic(path, data)
