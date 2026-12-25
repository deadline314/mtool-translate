<p align="right"><a href="development.md">English</a> | <b>繁體中文</b> | <a href="development.zh-CN.md">簡體中文</a></p>

# 開發、打包與發行

[← 回 README](../README.zh-TW.md)

## 從原始碼執行

需要 Python 3.10 以上（Windows 版 Python 已內建 tkinter）。

```powershell
pip install -r requirements.txt
python app.py                 # MTool翻譯器
python app.py --serve         # 遊戲翻譯中心
python app.py --self-check    # 自我檢查，結果寫到 self-check.txt
```

## 常用指令

`Makefile` 只是捷徑，實際邏輯都在 `build.py`；沒有 make 時用 `python build.py …` 也一樣。

| 指令 | 做什麼 |
|---|---|
| `make test` | 跑全部自動化檢查（`python -m unittest discover -s tests -t .`） |
| `make build` | 打包資料夾版並產生發行用 zip（預設，啟動約 0.6 秒） |
| `make onefile` | 打包成單一 exe（啟動約 1.7 秒，較容易被防毒誤判） |
| `make center` | 打包「翻譯中心」：開啟就是遊戲翻譯中心，翻譯器是裡面的子視窗 |
| `make release` | 發行下一個修訂版（1.0.0 已發行 → 1.0.1） |
| `make release VERSION=1.2.0` | 指定版本發行（不能比目前舊） |
| `make release-dry` | 演練：只檢查與打包，不 commit、不打 tag、不上傳 |
| `make publish TAG=v1.2.0` | 只把已打包的 zip 上傳到 GitHub Release |
| `make icon` | 重新產生程式圖示 |
| `make clean` | 刪除 `build`、`dist` |

打包會依序：安裝打包工具 → 跑全部自動化檢查 → 打包 → 用打包好的程式跑自我檢查（包含真的把主視窗建起來），任何一步失敗就停止。產物在 `dist\`。

## 發行流程

`make release` 會依序：

1. 檢查 git 狀態：要在 main、沒有未 commit 的修改、沒有落後遠端、版本沒發行過。
2. 把版本號改好並 commit。
3. 跑全部檢查並打包兩個程式（`dist` 裡你的設定與下載會保留）。
4. 推 commit、打 tag（例如 `v1.0.1`）並推上去。
5. 把兩個 zip 上傳到 GitHub Release（需要 [GitHub CLI](https://cli.github.com/) 並 `gh auth login`）。

- 打包失敗時，改好的版本號只留在本機；修正後再執行一次會接著發行同一個版本，不會跳號。
- 推 tag 後 GitHub Actions 也會自動打包上傳；本機與 Actions 走同一套步驟，Release 已存在時覆蓋同名附件。
- 每次推到 main 或開 PR，GitHub Actions 會在 Windows 上跑全部自動化檢查。
- 版本號只寫在 `translator/__init__.py` 的 `__version__`。

## 程式結構

| 位置 | 內容 |
|---|---|
| `translator/` | 翻譯核心，不依賴介面 |
| `translator/engines.py` | 翻譯服務。新增：寫子類別、在 `_FACTORIES` 註冊、在 `PROVIDERS` 加一筆，介面自動出現 |
| `translator/pipeline.py` | 批次、執行緒池、重試、斷路器、存檔、續翻、術語擷取 |
| `translator/formats.py` | 翻譯檔格式（繼承 `TranslationFormat`） |
| `translator/text.py` | 控制碼遮罩、回應解析、術語表整理 |
| `games/` | 遊戲翻譯中心的引擎轉接器。新增引擎：繼承 `games/base.py` 的 `Adapter`（detect／is_installed／install），加進 `games/__init__.py` 的 `ADAPTERS` |
| `games/unity.py`、`unity_text.py`、`mtt_font.cs` | Unity：安裝 XUnity、抽文字預翻、Unity 6 缺字外掛 |
| `games/rpgmaker.py`、`rpgmaker_text.py`、`mtt_translate.js` | RPG Maker：外掛安裝、抽文字、遊戲內顯示時換字 |
| `games/wolf.py`、`wolf_sjis.py` | WOLF：解包、寫回、Shift-JIS 借字 |
| `games/clickteam.py`、`tyrano.py`、`pgmmv.py`、`twofish.py` | 其他引擎；`twofish.py` 是 Pixel Game Maker MV 資料的解密 |
| `games/names.py` | 人名統一 |
| `games/others.py`、`procwatch.py` | 只偵測的引擎、監看遊戲啟動 |
| `hub.py`、`center.py` | 遊戲翻譯中心視窗與它的進入點 |
| `game_server.py` | 遊戲即時翻譯伺服器（只接受 `127.0.0.1:6000`）與整批翻譯接力 |
| `local_model.py`、`service_picker.py` | 本地模型下載與啟動、選擇翻譯服務視窗 |
| `batch_translate.py` | 一次翻好整個資料夾的遊戲 |
| `app.py`、`ui_widgets.py` | MTool翻譯器介面、Hover 說明、拖放 |
| `settings.py`、`runtime.py` | 設定讀寫、存放位置、打包資源、自我檢查 |
| `build.py`、`Makefile`、`.github/workflows/` | 打包、發行、CI |
| `tests/` | 自動化檢查。翻譯服務用本機假伺服器模擬，介面測試會開真的視窗操作一遍 |
| `pm/` | 開發票券（需求、驗收、測試流程） |

## 本機設定

- `settings.json`：介面設定與 API 金鑰，明碼存在本機，已加入 `.gitignore`。
- `.env`：放遊戲的資料夾 `GAME_DIRS`，參考 `.env.example`，不會進 git。
- `downloads\`：下載的 BepInEx、XUnity、字型包、llama.cpp、模型快取，不會進 git。
