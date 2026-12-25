"""讓整款遊戲的名詞翻法一致：先定每個名字的譯名，當術語表交給翻譯服務；已經翻好但叫法不同的句子退回去重翻。"""
import collections
import os
import re

from translator import read_json, write_json_atomic
from translator.text import CODE_RE

KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
NAME_TAG = re.compile(r"\\n[cr]?<([^<>]+)>", re.I)     # 對話框名牌：外掛另外換，不算句子裡的內容
WORD = re.compile(r"[㐀-鿿A-Za-z・]{2,}")
KATAKANA = re.compile(r"[ァ-ヺー・]{3,}")
SOUND = re.compile(r"(.{1,4})\1|.*[ッー]$")             # 「ドキドキ」「ビクッ」：擬聲詞每次翻得不同才自然
MIN_LINES = 5         # 提到的句子少於這個數，看不出哪個叫法才是主流
MAX_SAMPLES = 400
MAX_NGRAM = 10


def usable(name):
    """能不能當術語：沒有假名的不會翻錯；短的平假名（「あい」）會誤中一般字詞（「あいつ」）。"""
    return len(name) >= 2 and bool(KANA.search(name)) and not (len(name) <= 3 and re.fullmatch("[ぁ-ゖー]+", name)) \
        and not re.search(r"[\\%\[\]<>{}=\n]", name)


def _pattern(name, longer):
    """句子裡的這個名字：片假名前後不能還是片假名（「ミア」不算「プレミアム」）；是別的長名字的一部分也不算。"""
    rx = re.escape(name)
    if re.match("[ァ-ヺー]", name):
        rx = "(?<![ァ-ヺー])" + rx
    if re.search("[ァ-ヺー]$", name):
        rx += "(?![ァ-ヺー])"
    for other in longer:
        i = other.find(name)
        before, after = re.escape(other[:i]), re.escape(other[i + len(name):])
        rx = (f"(?<!{before})" if before else "") + rx + (f"(?!{after})" if after else "")
    return re.compile(rx)


def _grams(text):
    return {w[i:i + n] for w in WORD.findall(text) for n in range(2, MAX_NGRAM + 1) for i in range(len(w) - n + 1)}


def _mainstream(inside, outside):
    """提到這個名字的譯文裡過半都有、其他譯文裡幾乎沒有的詞＝目前主流的叫法；看不出來回傳空字串。"""
    count = collections.Counter(g for v in inside for g in _grams(v))
    best = [g for g, c in count.most_common(200) if c * 2 >= len(inside)]
    best = [g for g in best if sum(g in v for v in outside) <= len(outside) * 0.02]
    if not best:
        return ""
    top = max(count[g] for g in best)
    return max((g for g in best if count[g] >= top * 0.95), key=len)


def frequent_words(lines):
    """整款遊戲常出現的片假名詞（人名、地名、物品、招式多半在這裡）。"""
    count = collections.Counter(w for s in lines for w in set(KATAKANA.findall(CODE_RE.sub("\n", s))))
    return [w for w, c in count.items() if c >= MIN_LINES and not SOUND.match(w)]


def unify(names, mapping, words=()):
    """回傳 (術語表 {原名: 譯名}, 叫法不同、要重翻的原文)。mapping：目前的 {原文: 譯文}，不會被改動。
    words：不確定是不是名詞的常見詞；主流叫法跟單獨翻的完全不像（可能只是常一起出現的別的詞）就不收。"""
    words = set(words) - set(names)
    names = sorted({n for n in (*names, *words) if usable(n)}, key=len, reverse=True)
    done = [(k, NAME_TAG.sub("", k), v) for k, v in mapping.items() if v and v != k]
    terms, redo = {}, set()
    for name in names:
        rx = _pattern(name, [o for o in names if name in o and o != name])
        mentions = [(k, v) for k, plain, v in done if name in plain and k != name and rx.search(plain)]
        own = (mapping.get(name) or "").strip()
        term = own if own != name and not KANA.search(own) and len(own) <= len(name) * 2 + 2 else ""
        if len(mentions) >= MIN_LINES and not (term and sum(term in v for _, v in mentions) * 2 >= len(mentions)):
            step = max(1, len(mentions) // MAX_SAMPLES)
            others = [v for k, plain, v in done[::max(1, len(done) // 2000)] if name not in plain]
            common = _mainstream([v for _, v in mentions[::step]], others)
            # 主流叫法只是單獨譯名的一部分（「史萊姆」的「萊姆」），而完整的也有句子在用：取完整的
            if common and not (common in term and sum(term in v for _, v in mentions) * 10 >= len(mentions)):
                term = common
            if name in words and not (common and set(term) & set(own) and
                                      2 * sum(common in v for _, v in mentions) >= len(mentions)):
                continue
        if term:
            terms[name] = term
            redo.update(k for k, v in mentions if term not in v)
    return terms, redo


def translate_consistently(store, people, lines, translate, log=print):
    """先翻人名、定下譯名再翻全部；翻完再找出常見的名詞，叫法不一致的句子重翻。回傳翻譯結果。store：譯文檔。"""
    words, result = [], {}
    for extra in (False, True):
        mapping = read_json(store) if os.path.exists(store) else {}
        if extra:
            words = [w for w in frequent_words(lines) if usable(w)]
        if any(n not in mapping for n in (*people, *words)):
            log("階段 3/4：翻常見名詞" if extra else "階段 1/4：先翻人名")
            first = translate([*people, *words], store, log)
            if first.get("stopped"):
                return first
            mapping = read_json(store)
        terms, redo = unify(people, mapping, words)
        if extra and not redo:
            break
        old = {k: mapping.pop(k) for k in redo}
        mapping.update(terms)
        write_json_atomic(store, mapping)
        log(f"名詞 {len(terms):,} 個；叫法不一致、重翻 {len(old):,} 條")
        log("階段 4/4：統一名詞叫法" if extra else "階段 2/4：翻整款文字")
        try:
            result = translate(lines, store, log, glossary=terms)
        finally:
            now = read_json(store)
            wanted = set(lines)     # 整段的舊譯文不放回去：逐行的新譯文會接手；沒重翻成的單行才用舊的頂著
            back = {k: v for k, v in old.items() if k in wanted and now.get(k, k) == k}
            if back:
                write_json_atomic(store, {**now, **back})
        if result.get("stopped"):
            break
    return result
