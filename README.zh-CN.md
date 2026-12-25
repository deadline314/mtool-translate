<p align="right"><a href="README.md">English</a> | <a href="README.zh-TW.md">繁体中文</a> | <b>简体中文</b></p>

<p align="center"><img src="assets/logo-zh-CN.svg" alt="MTool 翻译器" width="560"></p>

<p align="center">
  <a href="https://github.com/deadline314/mtool-translate/releases"><img alt="下载" src="https://img.shields.io/github/v/release/deadline314/mtool-translate?label=%E4%B8%8B%E8%BC%89"></a>
  <a href="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml"><img alt="自动检查" src="https://github.com/deadline314/mtool-translate/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4">
</p>

把日文游戏直接变成中文：双击游戏就自动装好翻译，用本机的 AI 模型整款翻好，**之后不用任何工具，直接开游戏就是中文**。
也能翻 MTool 导出的原文档，交回 MTool 加载。

## 能做什么

- **9 种引擎自动翻译**：Unity、Unreal Engine、RPG Maker MV/MZ、RPG Maker VX Ace、WOLF RPG Editor、Clickteam Fusion、TyranoScript、Pixel Game Maker MV、Godot 4。认出引擎、装好翻译、整款预先翻完。
- **本地 AI，免费、离线、不限量**：自动下载 llama.cpp 与日翻中专用模型（Sakura-GalTransl），AMD／NVIDIA／Intel 显卡都能跑；简体自动转台湾用语繁体。
- **翻得像游戏**：人名前后一致、术语表、前文参考；`\C[2]`、`<color>` 这类控制码不会被翻坏。
- **整个文件夹一次翻好**：一行指令把上百款游戏全部装好、翻完；中断了再跑会接着翻。
- **字体不破版**：保留游戏原本的字体和大小，只补缺的中文字；WOLF 2.x 的 Shift-JIS 也有借字方案。
- **不怕弄坏**：每个改动都有备份，一键「还原原版」。
- **还有接力**：选的服务额度用完或被挡，就自动换 DeepL、Microsoft、Google 或本地模型接着翻。

| 引擎 | 怎么翻 | 字体 |
|---|---|---|
| Unity（Mono／IL2CPP） | BepInEx + XUnity.AutoTranslator，数据档文字整批预翻 | 保留原字体，缺字才补 |
| RPG Maker MV／MZ | 游戏内插件，显示时换成译文 | 中文用微软正黑体 |
| WOLF RPG Editor 2.2 以后 | 解包、翻好、写回 | 保留游戏附的 `.ttf` 并补缺字，其余用微软正黑体 |
| Clickteam Fusion 2.5 | 重写游戏 exe | 微软正黑体 |
| TyranoScript | 写回剧本 | 加上微软正黑体 |
| Pixel Game Maker MV | 写回 `project.json` | 微软正黑体 |
| RPG Maker VX Ace | 翻译脚本插进加密封包 | 保留原字体，缺字用微软正黑体 |
| Godot 4 | `override.cfg` 的 autoload 经由 Godot 翻译换成译文 | 保留原字体，缺字由系统补 |
| Unreal Engine（有 `.utoc`＋`.ucas` 的） | 加上 Unreal 自己的语言文件，不动游戏封包 | 保留原字体，缺字由引擎补 |
| RPG Maker XP／VX、吉里吉里、Ren'Py、Godot 3 | 用 MTool 导出原文，交给本程序翻 | — |

各引擎的细节、备份位置与特例：[docs/engines.zh-CN.md](docs/engines.zh-CN.md)

## 快速开始

1. 到 [Releases](https://github.com/deadline314/mtool-translate/releases) 下载 `TranslationCenter-v<版本>-windows.zip`，解压。（只翻 MTool 导出文件的话，下载 `MToolTranslator-v<版本>-windows.zip`。）
2. 打开 `翻譯中心\翻譯中心.exe`。
3. 第一次在「选择翻译服务」选 **本地模型 Sakura-GalTransl 7B**，会自动下载（约 4.3 GB）。
4. 双击任何游戏的 exe。翻译中心认出引擎后自动装好翻译、整款翻完，**重开游戏就是中文**。或按「加入遊戲…」选文件夹，不用先开游戏就能直接翻。

设置与记录存在 exe 旁边，整个文件夹带着走就好；更新版本时把新的 zip 解压覆盖旧文件夹，设置会保留。

## 常用指令

| 想做的事 | 指令 |
|---|---|
| 开翻译中心 | `翻譯中心.exe`（或 `MTool翻譯器.exe --serve`） |
| 翻 MTool 导出的原文档 | 把 `ManualTransFile.json` 拖到 `MTool翻譯器.exe` 上 |
| 一次翻好整个文件夹的游戏 | `python batch_translate.py D:\Games` |
| 只装插件、导入现成的 MTool 译文（很快） | `python batch_translate.py --quick D:\Games` |
| 指定翻译服务设置档 | `python batch_translate.py --settings my.json D:\Games` |
| 不给文件夹时用 `.env` 的 `GAME_DIRS` | `python batch_translate.py` |
| 出问题时产生检查报告 | `MTool翻譯器.exe --self-check` → `self-check.txt` |

`batch_translate.py` 会先把每款游戏装好、导入既有译文（装完就能玩），再把剩下的翻完；运行中的游戏会跳过。`.env` 的写法见 [.env.example](.env.example)。

## 翻译速度

![翻一整款 WOLF 游戏要多久](assets/speed-zh-CN.svg)

本地模型、云端服务、接力顺序与名词一致性的做法：[docs/translation.zh-CN.md](docs/translation.zh-CN.md)

## 文档

| 文档 | 内容 |
|---|---|
| [docs/engines.zh-CN.md](docs/engines.zh-CN.md) | 各引擎的做法、译文存放位置、常见问题（路径、字体、IL2CPP、WOLF 语系） |
| [docs/translation.zh-CN.md](docs/translation.zh-CN.md) | MTool 翻译档流程、翻译服务、本地模型、术语表、控制码保护、错误处理 |
| [docs/development.zh-CN.md](docs/development.zh-CN.md) | 从源代码运行、打包（`make build`）、发行（`make release`）、程序结构 |

## 授权

代码采 [Unlicense](LICENSE)（公众领域）。自动下载的 Sakura 模型为 CC BY-NC-SA（不可商用）；BepInEx、XUnity.AutoTranslator、UberWolf、WolfTL 依各自授权。
