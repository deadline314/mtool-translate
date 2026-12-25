<p align="right"><b>English</b> | <a href="README.zh-TW.md">繁體中文</a> | <a href="README.zh-CN.md">简体中文</a></p>

<p align="center"><img src="assets/logo.svg" alt="MTool Translator" width="560"></p>

<p align="center">
  <a href="https://github.com/deadline314/mtool-translate/releases"><img alt="Download" src="https://img.shields.io/github/v/release/deadline314/mtool-translate?label=download"></a>
  <a href="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4">
</p>

Turn Japanese games into Chinese (Traditional, Taiwan usage). Double-click a game and the translation is installed for you, the whole game is translated by an AI model running on your own PC, and **from then on the game simply opens in Chinese, with no tool running**.
It also translates the source files that MTool exports, ready to load back into MTool.

## What it does

- **Automatic translation for 9 engines**: Unity, Unreal Engine, RPG Maker MV/MZ, RPG Maker VX Ace, WOLF RPG Editor, Clickteam Fusion, TyranoScript, Pixel Game Maker MV and Godot 4. It recognizes the engine, installs the translation and translates the whole game up front.
- **Local AI: free, offline, unlimited**: downloads llama.cpp and a model trained for Japanese→Chinese (Sakura-GalTransl). Runs on AMD, NVIDIA and Intel GPUs; output is converted to Taiwan-style Traditional Chinese.
- **Reads like a game**: consistent character names, a glossary and previous-line context; control codes such as `\C[2]` and `<color>` are never broken.
- **A whole folder at once**: one command installs and translates hundreds of games; run it again after an interruption and it picks up where it stopped.
- **Fonts that don't break the layout**: keeps the game's own font and size and only fills in missing Chinese glyphs; old Shift-JIS WOLF games get a glyph-borrowing font.
- **Safe to try**: every change is backed up, and "Restore original" undoes it.
- **Relay between services**: when the chosen service runs out of quota or is blocked, DeepL, Microsoft, Google or the local model takes over.

| Engine | How | Font |
|---|---|---|
| Unity (Mono / IL2CPP) | BepInEx + XUnity.AutoTranslator, text from the data files pre-translated | Game font kept, missing glyphs filled |
| RPG Maker MV / MZ | In-game plugin swaps text as it is drawn | Microsoft JhengHei for Chinese |
| WOLF RPG Editor 2.2+ | Unpack, translate, write back | Game `.ttf` kept, missing glyphs added; otherwise Microsoft JhengHei |
| Clickteam Fusion 2.5 | Rewrites the game exe | Microsoft JhengHei |
| TyranoScript | Writes into the scenario scripts | Adds Microsoft JhengHei |
| Pixel Game Maker MV | Writes into `project.json` | Microsoft JhengHei |
| RPG Maker VX Ace | Translation script inserted into the encrypted archive | Game font kept, missing glyphs in Microsoft JhengHei |
| Godot 4 | `override.cfg` autoload swaps text through Godot's translations | Game font kept, system fallback |
| Unreal Engine (IoStore, `.utoc` + `.ucas`) | Adds Unreal's own language files; game archives untouched | Game font kept, engine fallback |
| RPG Maker XP / VX, KiriKiri, Ren'Py, Godot 3 | Export with MTool, translate here, load back into MTool | — |

Per-engine details, backups and special cases: [docs/engines.md](docs/engines.md)

## Quick start

1. Download `TranslationCenter-v<version>-windows.zip` from [Releases](https://github.com/deadline314/mtool-translate/releases) and unzip it. (Only translating MTool exports? Take `MToolTranslator-v<version>-windows.zip`.)
2. Open `翻譯中心\翻譯中心.exe` (Game Translation Center).
3. The first time, choose the local model **Sakura-GalTransl 7B** under "選擇翻譯服務" (Choose service). It downloads automatically (about 4.3 GB).
4. Double-click any game's exe. The center recognizes the engine, installs the translation and translates the whole game. **Restart the game and it is in Chinese.** Or click 加入遊戲… (Add game) and pick a folder to translate it without opening the game first.

Settings and logs live next to the exe, so the folder is portable. To update, unzip the new release over the old folder; your settings are kept.

## Commands

| To do this | Run |
|---|---|
| Open the translation center | `翻譯中心.exe` (or `MTool翻譯器.exe --serve`) |
| Translate an MTool export | Drag `ManualTransFile.json` onto `MTool翻譯器.exe` |
| Translate every game in a folder | `python batch_translate.py D:\Games` |
| Only install and import existing MTool translations (fast) | `python batch_translate.py --quick D:\Games` |
| Use a specific service settings file | `python batch_translate.py --settings my.json D:\Games` |
| Use `GAME_DIRS` from `.env` when no folder is given | `python batch_translate.py` |
| Write a diagnostics report | `MTool翻譯器.exe --self-check` → `self-check.txt` |

`batch_translate.py` first installs every game and imports any existing translation (playable right away), then translates the rest. Games that are running are skipped. See [.env.example](.env.example) for the `.env` format.

## Speed

![Time to translate a whole WOLF game](assets/speed.svg)

Local models, cloud services, the relay order and how names stay consistent: [docs/translation.md](docs/translation.md)

## Documentation

| Document | Covers |
|---|---|
| [docs/engines.md](docs/engines.md) | How each engine is handled, where translations are stored, troubleshooting (paths, fonts, IL2CPP, WOLF locale) |
| [docs/translation.md](docs/translation.md) | MTool file workflow, translation services, local models, glossary, control-code protection, error handling |
| [docs/development.md](docs/development.md) | Running from source, building (`make build`), releasing (`make release`), code layout |

The app's interface is in Traditional Chinese; button names in this document are given in Chinese with an English gloss.

## License

The code is released under the [Unlicense](LICENSE) (public domain). The downloaded Sakura models are CC BY-NC-SA (non-commercial); BepInEx, XUnity.AutoTranslator, UberWolf and WolfTL keep their own licenses.
