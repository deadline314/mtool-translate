<p align="right"><a href="README.md">English</a> | <b>繁體中文</b> | <a href="README.zh-CN.md">簡體中文</a></p>

<p align="center"><img src="assets/logo-zh-TW.svg" alt="MTool 翻譯器" width="560"></p>

<p align="center">
  <a href="https://github.com/deadline314/mtool-translate/releases"><img alt="下載" src="https://img.shields.io/github/v/release/deadline314/mtool-translate?label=%E4%B8%8B%E8%BC%89"></a>
  <a href="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml"><img alt="自動檢查" src="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4">
</p>

把日文遊戲直接變成中文：雙擊遊戲就自動裝好翻譯，用本機的 AI 模型整款翻好，**之後不用任何工具，直接開遊戲就是中文**。
也能翻 MTool 匯出的原文檔，交回 MTool 載入。

## 能做什麼

- **9 種引擎自動翻譯**：Unity、Unreal Engine、RPG Maker MV/MZ、RPG Maker VX Ace、WOLF RPG Editor、Clickteam Fusion、TyranoScript、Pixel Game Maker MV、Godot 4。認出引擎、裝好翻譯、整款預先翻完。
- **本地 AI，免費、離線、不限量**：自動下載 llama.cpp 與日翻中專用模型（Sakura-GalTransl），AMD／NVIDIA／Intel 顯卡都能跑；簡體自動轉台灣用語繁體。
- **翻得像遊戲**：人名前後一致、術語表、前文參考；`\C[2]`、`<color>` 這類控制碼不會被翻壞。
- **整個資料夾一次翻好**：一行指令把上百款遊戲全部裝好、翻完；中斷了再跑會接著翻。
- **字型不破版**：保留遊戲原本的字型和大小，只補缺的中文字；WOLF 2.x 的 Shift-JIS 也有借字方案。
- **不怕弄壞**：每個改動都有備份，一鍵「還原原版」。
- **還有接力**：選的服務額度用完或被擋，就自動換 DeepL、Microsoft、Google 或本地模型接著翻。

| 引擎 | 怎麼翻 | 字型 |
|---|---|---|
| Unity（Mono／IL2CPP） | BepInEx + XUnity.AutoTranslator，資料檔文字整批預翻 | 保留原字型，缺字才補 |
| RPG Maker MV／MZ | 遊戲內外掛，顯示時換成譯文 | 中文用微軟正黑體 |
| WOLF RPG Editor 2.2 以後 | 解包、翻好、寫回 | 保留遊戲附的 `.ttf` 並補缺字，其餘用微軟正黑體 |
| Clickteam Fusion 2.5 | 重寫遊戲 exe | 微軟正黑體 |
| TyranoScript | 寫回劇本 | 加上微軟正黑體 |
| Pixel Game Maker MV | 寫回 `project.json` | 微軟正黑體 |
| RPG Maker VX Ace | 翻譯腳本插進加密封包 | 保留原字型，缺字用微軟正黑體 |
| Godot 4 | `override.cfg` 的 autoload 經由 Godot 翻譯換成譯文 | 保留原字型，缺字由系統補 |
| Unreal Engine（有 `.utoc`＋`.ucas` 的） | 加上 Unreal 自己的語言檔，不動遊戲封包 | 保留原字型，缺字由引擎補 |
| RPG Maker XP／VX、吉里吉里、Ren'Py、Godot 3 | 用 MTool 匯出原文，交給本程式翻 | — |

各引擎的細節、備份位置與特例：[docs/engines.zh-TW.md](docs/engines.zh-TW.md)

## 快速開始

1. 到 [Releases](https://github.com/deadline314/mtool-translate/releases) 下載 `TranslationCenter-v<版本>-windows.zip`，解壓。（只翻 MTool 匯出檔的話，下載 `MToolTranslator-v<版本>-windows.zip`。）
2. 打開 `翻譯中心\翻譯中心.exe`。
3. 第一次在「選擇翻譯服務」選 **本地模型 Sakura-GalTransl 7B**，會自動下載（約 4.3 GB）。
4. 雙擊任何遊戲的 exe。翻譯中心認出引擎後自動裝好翻譯、整款翻完，**重開遊戲就是中文**。或按「加入遊戲…」選資料夾，不用先開遊戲就能直接翻。

設定與記錄存在 exe 旁邊，整個資料夾帶著走就好；更新版本時把新的 zip 解壓覆蓋舊資料夾，設定會保留。

## 常用指令

| 想做的事 | 指令 |
|---|---|
| 開翻譯中心 | `翻譯中心.exe`（或 `MTool翻譯器.exe --serve`） |
| 翻 MTool 匯出的原文檔 | 把 `ManualTransFile.json` 拖到 `MTool翻譯器.exe` 上 |
| 一次翻好整個資料夾的遊戲 | `python batch_translate.py D:\Games` |
| 只裝外掛、匯入現成的 MTool 譯文（很快） | `python batch_translate.py --quick D:\Games` |
| 指定翻譯服務設定檔 | `python batch_translate.py --settings my.json D:\Games` |
| 不給資料夾時用 `.env` 的 `GAME_DIRS` | `python batch_translate.py` |
| 出問題時產生檢查報告 | `MTool翻譯器.exe --self-check` → `self-check.txt` |

`batch_translate.py` 會先把每款遊戲裝好、匯入既有譯文（裝完就能玩），再把剩下的翻完；執行中的遊戲會跳過。`.env` 的寫法見 [.env.example](.env.example)。

## 翻譯速度

![翻一整款 WOLF 遊戲要多久](assets/speed-zh-TW.svg)

本地模型、雲端服務、接力順序與名詞一致性的做法：[docs/translation.zh-TW.md](docs/translation.zh-TW.md)

## 文件

| 文件 | 內容 |
|---|---|
| [docs/engines.zh-TW.md](docs/engines.zh-TW.md) | 各引擎的做法、譯文存放位置、常見問題（路徑、字型、IL2CPP、WOLF 語系） |
| [docs/translation.zh-TW.md](docs/translation.zh-TW.md) | MTool 翻譯檔流程、翻譯服務、本地模型、術語表、控制碼保護、錯誤處理 |
| [docs/development.zh-TW.md](docs/development.zh-TW.md) | 從原始碼執行、打包（`make build`）、發行（`make release`）、程式結構 |

## 授權

程式碼採 [Unlicense](LICENSE)（公眾領域）。自動下載的 Sakura 模型為 CC BY-NC-SA（不可商用）；BepInEx、XUnity.AutoTranslator、UberWolf、WolfTL 依各自授權。
