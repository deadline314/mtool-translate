"""把資料夾裡的遊戲一次全部翻好、裝好：之後直接開遊戲的 exe 就是中文，不用開翻譯中心。

用法：
    python batch_translate.py [--settings 設定檔] [--quick] [遊戲資料夾或放遊戲的資料夾 ...]
    不給資料夾就用 .env 的 GAME_DIRS（多個用 ; 分隔）。

- 第一輪：裝外掛、匯入遊戲資料夾裡 MTool 的譯文（很快，裝完就能玩）。第二輪：把還沒翻的翻完。--quick 只做第一輪。
- 中斷了再跑一次會接著翻；執行中的遊戲會跳過。
- 畫面印進度（每 10 秒一行）與統計，細節寫在 logs/batch_translate.log。
"""
import argparse
import logging
import os
import sys
import time

import games
from game_server import stop_local, translate_with_fallback
from games import procwatch
from games.base import listdir
from runtime import app_dir
from settings import load_settings
from translator import TranslatorError

log = logging.getLogger("batch")
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_DEPTH = 3            # 解壓後常多包一兩層
PROGRESS_EVERY = 10      # 秒
SHOWN = ("階段 ", "共 ", "啟動本地模型", "使用 ", "名詞 ", "略過 ")      # 也印在畫面上的訊息；都不含遊戲文字


def load_env(path=os.path.join(HERE, ".env")):
    """極簡 .env：KEY=VALUE 一行一個，# 開頭是註解。"""
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and not k.startswith("#"):
                    env[k.strip()] = v.strip().strip('"')
    return env


def game_in(folder):
    """folder 裡（含往下幾層）的遊戲；沒有回傳 None。"""
    level = [folder]
    for _ in range(MAX_DEPTH + 1):
        below = []
        for f in level:
            for adapter in games.ADAPTERS:
                info = adapter.detect(f)
                if info is not None:
                    return games.Game(f, adapter, info)
            below += [p for p in (os.path.join(f, n) for n in sorted(listdir(f))) if os.path.isdir(p)]
        level = below
    return None


def find_all(paths):
    for p in paths:
        if any(a.detect(p) is not None for a in games.ADAPTERS):
            yield game_in(p)
            continue
        for n in sorted(listdir(p)):
            g = game_in(os.path.join(p, n)) if os.path.isdir(os.path.join(p, n)) else None
            if g:
                yield g


def running(game):
    root = os.path.normcase(game.root) + os.sep
    return any(os.path.normcase(procwatch.exe_path(pid) or "").startswith(root) for pid in procwatch.list_pids())


def say(message):
    log.info(message)
    if message.startswith(SHOWN):
        print("  " + message, flush=True)


def show_progress(job):
    """翻譯中每隔幾秒印一行進度。"""
    last = 0.0

    def progress(p):
        nonlocal last
        now = time.monotonic()
        if now - last >= PROGRESS_EVERY or p.done >= p.total:
            last = now
            left = f"，約剩 {p.eta / 60:.0f} 分鐘" if p.eta else ""
            print(f"  {p.done:,} / {p.total:,} 行（{p.percent:.0f}%）{left}", flush=True)
    job.on_progress = progress


def run(found, settings_path, quick=False):
    """回傳失敗的遊戲數。"""
    bad = 0

    def translate(lines, out_path, on_log, glossary=None):
        return translate_with_fallback(load_settings(settings_path), lines, out_path, on_log, on_start=show_progress,
                                       glossary=glossary, keep_local=True)

    for full in (False,) if quick else (False, True):
        for i, g in enumerate(found, 1):
            a = g.adapter
            if full and not a.needs_translator:
                continue                          # 第一輪就裝好了
            if not full and a.needs_translator and not a.quick_install:
                continue                          # 不先翻就不能裝（WOLF、Clickteam）
            if full and not a.quick_install and a.is_installed(g):
                continue
            t = time.monotonic()
            try:
                if games.status_of(g)[0] == games.UNSUPPORTED:
                    msg = "跳過：" + g.adapter.name + " 不能自動翻"
                    if full:
                        continue
                elif running(g):
                    msg = "跳過：遊戲開著"
                else:
                    if full:
                        print(f"[翻譯 {i}/{len(found)}] {g.name[:30]}：開始", flush=True)
                    msg = a.install(g, log=say if full else log.info, **({"translate": translate} if full else {}))
            except (games.InstallError, TranslatorError) as e:
                bad += 1
                log.error("%s: %s", g.root, e)
                msg = f"失敗：{str(e)[:150]}"
            except Exception as e:                # 一款出錯不影響其他款
                bad += 1
                log.exception("%s", g.root)
                msg = f"程式錯誤：{type(e).__name__}（詳情在記錄檔）"
            print(f"[{'翻譯' if full else '安裝'} {i}/{len(found)}] {g.name[:30]}：{msg}（{time.monotonic() - t:.0f} 秒）", flush=True)
    return bad


def main(argv=None):
    sys.stdout.reconfigure(errors="replace")      # 主控台是 cp950 時，日文檔名印不出來也不要當掉
    ap = argparse.ArgumentParser(description="把資料夾裡的遊戲一次全部翻好")
    ap.add_argument("folders", nargs="*")
    ap.add_argument("--settings", default=os.path.join(app_dir(), "settings.json"), help="翻譯服務設定檔（翻譯中心存的 settings.json）")
    ap.add_argument("--quick", action="store_true", help="只裝外掛、匯入 MTool 譯文，不翻其他的")
    a = ap.parse_args(argv)
    folders = a.folders or [p for p in load_env().get("GAME_DIRS", "").split(";") if p]
    if not folders:
        ap.error("請給遊戲資料夾，或在 .env 設定 GAME_DIRS（參考 .env.example）")
    os.makedirs(os.path.join(app_dir(), "logs"), exist_ok=True)
    logging.basicConfig(filename=os.path.join(app_dir(), "logs", "batch_translate.log"), encoding="utf-8",
                        level=logging.INFO, format="%(asctime)s %(message)s")
    found = list(find_all(folders))
    print(f"找到 {len(found)} 款遊戲")
    try:
        return 1 if run(found, a.settings, a.quick) else 0
    finally:
        stop_local()


if __name__ == "__main__":
    sys.exit(main())
