<p align="right"><b>English</b> | <a href="engines.zh-TW.md">繁體中文</a> | <a href="engines.zh-CN.md">简体中文</a></p>

# How each engine is handled

[← Back to README](../README.md)

Once the translation center or `batch_translate.py` recognizes the engine, it installs the translation as described below. Every change is backed up, and "還原原版" (Restore original) undoes it.

- [Unity](#unity)
- [RPG Maker MV / MZ](#rpg-maker-mv--mz)
- [WOLF RPG Editor](#wolf-rpg-editor)
- [Clickteam Fusion 2.5](#clickteam-fusion-25)
- [TyranoScript](#tyranoscript)
- [Pixel Game Maker MV](#pixel-game-maker-mv)
- [Engines that can't be translated automatically](#engines-that-cant-be-translated-automatically)
- [Where translations are stored](#where-translations-are-stored)
- [Troubleshooting](#troubleshooting)

## Unity

- Installs BepInEx and [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator). Both Mono and IL2CPP work.
- Pulls text out of the game's data (scenes, assets, `Assembly-CSharp.dll`, IL2CPP metadata, StreamingAssets) and translates it all in advance, so lines are Chinese the moment they appear.
- **The game's own fonts are kept**; only glyphs the game font lacks are filled in.
  - TextMesh Pro: an `arialuni_sdf_*` bundle matching the Unity version is set as the fallback font.
  - Unity 6: font bundles lack Traditional glyphs, so a small plugin, `mtt_font`, fills missing glyphs from Microsoft JhengHei.
  - Legacy UGUI text: Unity already falls back to system fonts for missing glyphs; nothing to set.
  - Some older Unity versions don't support a fallback font. Only when the fallback fails to load is the whole font replaced, so missing glyphs don't turn into boxes.
- An XUnity someone else already installed (BepInEx or ReiPatcher) is left in place; only the pre-translation and settings are added.
- With local-only translation, the game never contacts a translation service; lines that weren't pre-translated stay in Japanese. The original settings are backed up as `Config.ini.mtt-backup`.
- Not supported: 32-bit IL2CPP, and IL2CPP metadata newer than BepInEx supports (currently v106 and later, e.g. some Unity 6.6 games).

## RPG Maker MV / MZ

- Installs the `MTT_Translate.js` plugin, which swaps text for its translation as it is drawn. The original `plugins.js` is backed up as `plugins.js.mtt-backup`.
- What gets translated:
  - Messages, menus, the database and plugin parameters.
  - Text drawn straight onto a canvas.
  - Language files of localization plugins such as IAVRA Localization.
  - `data` folders packed into the exe with Enigma Virtual Box (uncompressed). The exe itself isn't changed.
- Chinese is drawn in Microsoft JhengHei. Set the plugin parameter "字型" (Font) to `none` to keep the game's font.
- MTool translation files found in the game folder are imported, and Simplified Chinese is converted to Taiwan-style Traditional.
- Consistent names: each character's name is fixed first (preferring the most common rendering in existing translations), then used as a glossary for the other lines; older lines that disagree are retranslated.
- Internal command names are left alone and only translated when drawn: battle plugins compare those names to find images and crash if they change.
- When the translation center isn't running, the plugin doesn't wait for it and uses the translations stored in the game.

## WOLF RPG Editor

- Version 2.2 and later, 3.x, and Pro before and after 3.2.
- After the game closes, [UberWolf](https://github.com/Sinflower/UberWolf) unpacks the text archives and [WolfTL](https://github.com/Sinflower/WolfTL) extracts the text. The whole game is translated and written back.
- The original archives are renamed `*.wolf.mtt-backup`. MTool translation files in the game folder are reused line by line.
- Fonts: a `.ttf` shipped next to the exe is kept, with its missing Chinese glyphs added from Microsoft JhengHei (the original is backed up). Any other font is replaced with Microsoft JhengHei.
- WOLF 2.x stores text in Shift-JIS, which has no room for characters such as 你, 她 and 嗎. The tool borrows codes of kanji the game never uses and ships a matching font, `mtt_chinese.ttf`.
- Newer WOLF Pro games with `.pak` archives are handled the same way (tested with 3.722). WOLF Pro 3.5+ games that still use `.wolf` archives ignore modified data; the tool suggests MTool instead.
- Strings that match a real image or sound file name are never translated, because games build file paths from them.

## Clickteam Fusion 2.5

- The whole game is one exe. After the game closes, the on-screen text is extracted, translated, and written into a new exe that replaces the old one, with Microsoft JhengHei as the font.
- The original is renamed `*.exe.mtt-backup`.
- Text drawn as images can't be translated. Old (non-Unicode) and unrecognized builds are left untouched.

## TyranoScript

- After the game closes, translations are written straight into the scenario (`.ks`, `.js`) and Microsoft JhengHei is added to the fonts.
- Works with a plain folder, `app.asar`, and an archive appended to the exe.
- Backups are `*.mtt-backup` (for `app.asar`, only the header). Text drawn as images can't be translated.

## Pixel Game Maker MV

- After the game closes, translations and fonts are written into `project.json`; the original is backed up as `project.json.mtt-backup`.

## RPG Maker VX Ace

- Text is read straight from the encrypted `Game.rgss3a` (plus MTool's exported list, if the folder has one), and a translation script is inserted before `Main`.
- Only the script entry of the archive changes: the new scripts are appended and its 16-byte index entry is repointed. "Restore original" writes those bytes back and trims the file. Details are kept in `mtt_rgss_state.json`.
- The game font is kept. Characters it lacks become their Japanese form (說 → 説); the rest are drawn in Microsoft JhengHei at the same size.
- Old RPG Maker can't open folders whose path has characters outside the system code page (戯 on a Traditional Chinese system shows "File corrupted"). Rename that character.

## Godot 4

- An `override.cfg` next to the exe loads `mtt_godot.gd`; the `.pck` is never touched. Games packed into a single exe (no separate `.pck`) work the same way.
- Install starts the game once so the script can read out the game's own Japanese translation files; the game then closes itself.
- The Japanese text comes from the game's translation files, scenes, resources and compiled scripts. Sentences the game assembles at run time (numbers, names) are matched against the translated pattern. Japanese seen while playing that wasn't translated goes to `mtt_seen.json` and is picked up by the next install.
- The script path in `override.cfg` is absolute: install again after moving the game folder.

## Unreal Engine

- For games with `.utoc` + `.ucas` archives (UE 4.27 and later). Text is read from the archives, and the translation is added as Unreal's own language files in `<project>\Content\Localization\Game`. The game's archives are never touched; "Restore original" just deletes those files.
- Oodle-compressed archives are opened with the bundled `games\mtt_oodle.exe` (source in `tools/oodle`, built on the MIT-licensed [oozextract](https://github.com/lvlvllvlvllvlvl/oozextract)).
- The game font is kept; the engine draws missing characters with its built-in fallback font.
- Not covered: encrypted archives, text hard-coded without an Unreal text key, string tables, text drawn as images, and games that already ship their own language files. When two different sentences share one key, only the first is translated.

## Engines that can't be translated automatically

| Engine | Suggestion |
|---|---|
| RPG Maker XP / VX, older WOLF, WOLF Pro 3.5+ with `.wolf` archives, KiriKiri, Ren'Py, Godot 3 | Export the text with MTool, translate it with [MTool Translator](translation.md), load it back |
| Unreal with only `.pak` archives | LunaTranslator's on-screen OCR |

## Where translations are stored

Translations live in the game folder and can be edited by hand. They're never retranslated, and the translation center doesn't need to be running.

| Engine | File | To apply edits |
|---|---|---|
| RPG Maker | `mtt_translation.json` next to `index.html` | Save, restart the game |
| Unity | `BepInEx\Translation\zh-TW\Text\mtt_pretranslated.txt` (pre-translated), `_AutoGeneratedTranslations.txt` (translated during play) | Restart the game |
| WOLF | `_mtt_wolf\translation.json` | "還原原版" (Restore), then "安裝翻譯" (Install) |
| Clickteam Fusion | `mtt_translation.json` next to the exe | "還原原版" (Restore), then "安裝翻譯" (Install) |

## Troubleshooting

**A Unity game is installed but nothing is translated, and `BepInEx\LogOutput.log` shows `String conversion error`**
BepInEx can't read some Japanese paths. Rename the game's outer folder to English.

**The first launch of an IL2CPP Unity game takes a long time**
BepInEx needs 1–3 minutes to generate its files the first time. This is normal.

**A WOLF game shows `Cannot locate basic info data ...Game.dat`**
The folder name contains characters your system locale can't represent (kana on a Traditional Chinese cp950 system, for example), and older WOLF can't find its files. The original game fails in that folder too. Rename the folder without kana, or start the game with Locale Emulator in Japanese.

**The game starts but never responds, and the window title is a file path**
Usually another tool's injector (MTool's `version.dll`, `winmm.dll` and so on) is left in the game folder. Rename it to disable it and the game starts normally.

**Some text is still Japanese**
Text drawn as images can't be translated. In offline mode, Unity lines that weren't extracted stay in Japanese; play with the translation center open to translate them live.
