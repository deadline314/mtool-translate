<p align="right"><b>English</b> | <a href="translation.zh-TW.md">繁體中文</a> | <a href="translation.zh-CN.md">简体中文</a></p>

# Translation services and quality

[← Back to README](../README.md)

- [MTool file workflow](#mtool-file-workflow)
- [Translation services](#translation-services)
- [Local models](#local-models)
- [Relay: when one service fails, the next takes over](#relay-when-one-service-fails-the-next-takes-over)
- [Consistent names and terms](#consistent-names-and-terms)
- [Control-code protection](#control-code-protection)
- [Error handling and logs](#error-handling-and-logs)

## MTool file workflow

For engines that can't be translated automatically (RPG Maker XP / VX, KiriKiri, Ren'Py and others):

1. Open the game in MTool → translation page → "導出原文" (Export source) to get `ManualTransFile.json`.
2. Drag the file into the MTool Translator window (or use "瀏覽…" (Browse), or drop it on the exe icon). The output goes to `ManualTransFile_translated.json` in the same folder by default.
3. Pick a service and click "測試連線" (Test connection).
4. (Recommended) Click "自動擷取術語" (Extract terms) and review the glossary.
5. Click "開始翻譯" (Start).
6. Back in MTool's translation page → "加載翻譯文件" (Load translation), and choose the output file.

Stopping, closing the program or losing the network is fine: progress is saved every few seconds, and pressing Start again resumes without resending finished lines. If another program locks the output file, the result is saved as `*.recovered.json`.

## Translation services

| Kind | Services | Notes |
|---|---|---|
| Local AI (recommended) | Sakura-GalTransl, Tencent Hunyuan Hy-MT2 (downloaded automatically); Sakura (your own llama.cpp server) | Offline, unlimited, the most natural game dialogue |
| Local LLM | Ollama, LM Studio | Offline, with context and glossary |
| Cloud API | Claude, OpenAI, Gemini, DeepSeek, any OpenAI-compatible service | Context and glossary; needs a key |
| Translation API | DeepL (free 500,000 characters a month), Microsoft Translator (Azure F0, free 2 million a month) | Needs a key; no context, glossary enforced by replacement |
| Free | Google Translate (unofficial), MyMemory | No key; no context |

- Default model names may go stale; "取得模型清單" (Fetch models) asks the service.
- DeepL, Microsoft and Google receive many lines per request (DeepL up to 50, the others 100), dozens of times faster than one at a time. Google rate-limits heavy use (HTTP 429); the next service then takes over.
- MyMemory allows about 5,000 characters a day anonymously, about 50,000 with an email address.
- Ollama uses its native API with an 8,192-token context so prompts aren't silently cut.
- For a self-hosted local model, set concurrency to 1 and about 10 lines per batch. The automatically downloaded models run 16 parallel slots on their own.

## Local models

On first use the tool downloads llama.cpp (Vulkan build, works on AMD, NVIDIA and Intel GPUs) and the model, starts it in the background and stops it when done. Models go to `downloads\` next to the program by default; pick another location under "選擇翻譯服務" (Choose service) if drive C is short on space.

| Model | Download | Lines / minute | Notes |
|---|---|---|---|
| Sakura-GalTransl 7B (recommended) | 4.3 GB | about 1,400 | Most natural game wording, keeps 「」; outputs Simplified, converted to Taiwan Traditional with OpenCC |
| Sakura-GalTransl 14B | 8.2 GB | about half of 7B (estimate) | Best quality, needs 12 GB+ of VRAM |
| Tencent Hunyuan Hy-MT2 1.8B | 1.5 GB | about 1,100 | Smallest and fastest, close to Google, sometimes drops 「」 |
| Tencent Hunyuan Hy-MT2 7B | 4.6 GB | not measured | On par with GPT-4.1 for Japanese→Chinese at WMT25 |

Speeds were measured on an RX 9070 XT translating a WOLF game's dialogue; "實測速度" (Benchmark) measures your PC. Sakura is licensed CC BY-NC-SA (non-commercial).

![Time to translate a whole WOLF game](../assets/speed.svg)

## Relay: when one service fails, the next takes over

Batch translation relays in this order: the chosen service → DeepL / Microsoft if a key is set → Google → the local model. When quota runs out, a service blocks requests or some lines fail, the next one continues; finished lines are never retranslated.

At the bottom of "選擇翻譯服務" (Choose service) you can turn the relay off and use only the local model (`local_only`). Nothing then goes online, and Unity games never contact a translation service during play.

## Consistent names and terms

- **Glossary**: each batch's prompt includes only the terms that appear in that batch (and its context), with the required renderings. Lines that ignore a required rendering are retranslated once.
- **Term extraction**: the model scans the whole text first and lists names, places, items and skills with suggested renderings; anything not actually in the source is dropped.
- **Name unification** (games): each character's name is fixed before the rest is translated.
- **Previous-line context**: each batch carries the preceding source lines and their translations, so later batches see what was just translated.
- **Game background**: free text about characters and tone, added to the system prompt.

The glossary is saved next to the source file as `*.glossary.json`, in the same format as an MTool translation file (`{"source": "rendering"}`). Dropping another `*.glossary.json` into the window merges it.

## Control-code protection

Before sending, control codes are replaced with placeholders such as `[[0]]` and restored afterwards:

- RPG Maker `\C[2]`, `\V[1]`, `\N[1]`, `\{`
- Unity / YEP `<color=red>`, `<WordWrap>`
- Ren'Py `{w=0.5}`, `[name]`
- Tyrano / KiriKiri `[r]`
- Format strings such as `%1`, `%02d`, `{0}`

WOLF ruby `\r[漢字,かんじ]` keeps only the base text. Angle brackets around Japanese text, such as `<勇者の剣>`, are translated as text. A line with missing or extra placeholders is retried once and kept in Japanese if it still fails, so a broken control code never crashes the game.

When the model drops a line from a long passage, the passage is split and retried sentence by sentence.

## Error handling and logs

| Situation | What happens |
|---|---|
| Network down, server busy (5xx), rate limited (429) | Waits and retries (honoring Retry-After); Stop ends the wait immediately |
| Request too long, refused by a safety filter, output cut off | Splits the batch in half and resends; only the offending line stays untranslated |
| Wrong key, unknown model, quota exhausted | Stops right away with the reason; everything finished so far is saved |
| Several batches in a row fail, or requests keep being refused | Treated as a configuration problem and stopped, so no quota is wasted |
| A few lines never succeed | They stay in Japanese and the rest of the game continues |
| The existing output file is corrupt | Refuses to overwrite it; rename or move it first |

- Detailed logs go to `logs/` next to the program (rotated automatically). If the program sits in a read-only folder such as Program Files, settings and logs go to `%APPDATA%\MToolTranslator` instead.
- When something goes wrong, run `MTool翻譯器.exe --self-check` (or `python app.py --self-check`). It writes `self-check.txt` listing whether each component works.
