<p align="right"><a href="development.md">English</a> | <a href="development.zh-TW.md">繁体中文</a> | <b>简体中文</b></p>

# 开发、打包与发行

[← 回 README](../README.zh-CN.md)

## 从源代码运行

需要 Python 3.10 以上（Windows 版 Python 已内置 tkinter）。

```powershell
pip install -r requirements.txt
python app.py                 # MTool翻译器
python app.py --serve         # 游戏翻译中心
python app.py --self-check    # 自我检查，结果写到 self-check.txt
```

## 常用指令

`Makefile` 只是捷径，实际逻辑都在 `build.py`；没有 make 时用 `python build.py …` 也一样。

| 指令 | 做什么 |
|---|---|
| `make test` | 跑全部自动化检查（`python -m unittest discover -s tests -t .`） |
| `make build` | 打包文件夹版并产生发行用 zip（预设，启动约 0.6 秒） |
| `make onefile` | 打包成单一 exe（启动约 1.7 秒，较容易被杀毒误判） |
| `make center` | 打包「翻译中心」：打开就是游戏翻译中心，翻译器是里面的子窗口 |
| `make release` | 发行下一个修订版（1.0.0 已发行 → 1.0.1） |
| `make release VERSION=1.2.0` | 指定版本发行（不能比目前旧） |
| `make release-dry` | 演练：只检查与打包，不 commit、不打 tag、不上传 |
| `make publish TAG=v1.2.0` | 只把已打包的 zip 上传到 GitHub Release |
| `make icon` | 重新产生程序图标 |
| `make clean` | 删除 `build`、`dist` |

打包会依序：安装打包工具 → 跑全部自动化检查 → 打包 → 用打包好的程序跑自我检查（包含真的把主窗口建起来），任何一步失败就停止。产物在 `dist\`。

## 发行流程

`make release` 会依序：

1. 检查 git 状态：要在 main、没有未 commit 的修改、没有落后远程、版本没发行过。
2. 把版本号改好并 commit。
3. 跑全部检查并打包两个程序（`dist` 里你的设置与下载会保留）。
4. 推 commit、打 tag（例如 `v1.0.1`）并推上去。
5. 把两个 zip 上传到 GitHub Release（需要 [GitHub CLI](https://cli.github.com/) 并 `gh auth login`）。

- 打包失败时，改好的版本号只留在本机；修正后再运行一次会接着发行同一个版本，不会跳号。
- 推 tag 后 GitHub Actions 也会自动打包上传；本机与 Actions 走同一套步骤，Release 已存在时覆盖同名附件。
- 每次推到 main 或开 PR，GitHub Actions 会在 Windows 上跑全部自动化检查。
- 版本号只写在 `translator/__init__.py` 的 `__version__`。

## 程序结构

| 位置 | 内容 |
|---|---|
| `translator/` | 翻译内核，不依赖界面 |
| `translator/engines.py` | 翻译服务。添加：写子类别、在 `_FACTORIES` 注册、在 `PROVIDERS` 加一笔，界面自动出现 |
| `translator/pipeline.py` | 批量、线程池、重试、断路器、存盘、续翻、术语截取 |
| `translator/formats.py` | 翻译档格式（继承 `TranslationFormat`） |
| `translator/text.py` | 控制码遮罩、回应解析、术语表整理 |
| `games/` | 游戏翻译中心的引擎转接器。添加引擎：继承 `games/base.py` 的 `Adapter`（detect／is_installed／install），加进 `games/__init__.py` 的 `ADAPTERS` |
| `games/unity.py`、`unity_text.py`、`mtt_font.cs` | Unity：安装 XUnity、抽文字预翻、Unity 6 缺字插件 |
| `games/rpgmaker.py`、`rpgmaker_text.py`、`mtt_translate.js` | RPG Maker：插件安装、抽文字、游戏内显示时换字 |
| `games/wolf.py`、`wolf_sjis.py` | WOLF：解包、写回、Shift-JIS 借字 |
| `games/clickteam.py`、`tyrano.py`、`pgmmv.py`、`twofish.py` | 其他引擎；`twofish.py` 是 Pixel Game Maker MV 数据的解密 |
| `games/names.py` | 人名统一 |
| `games/others.py`、`procwatch.py` | 只侦测的引擎、监看游戏启动 |
| `hub.py`、`center.py` | 游戏翻译中心窗口与它的进入点 |
| `game_server.py` | 游戏实时翻译服务器（只接受 `127.0.0.1:6000`）与整批翻译接力 |
| `local_model.py`、`service_picker.py` | 本地模型下载与启动、选择翻译服务窗口 |
| `batch_translate.py` | 一次翻好整个文件夹的游戏 |
| `app.py`、`ui_widgets.py` | MTool翻译器界面、Hover 说明、拖放 |
| `settings.py`、`runtime.py` | 设置读写、存放位置、打包资源、自我检查 |
| `build.py`、`Makefile`、`.github/workflows/` | 打包、发行、CI |
| `tests/` | 自动化检查。翻译服务用本机假服务器模拟，界面测试会开真的窗口操作一遍 |
| `pm/` | 开发票券（需求、验收、测试流程） |

## 本机设置

- `settings.json`：界面设置与 API 密钥，明码存在本机，已加入 `.gitignore`。
- `.env`：放游戏的文件夹 `GAME_DIRS`，参考 `.env.example`，不会进 git。
- `downloads\`：下载的 BepInEx、XUnity、字体包、llama.cpp、模型缓存，不会进 git。
