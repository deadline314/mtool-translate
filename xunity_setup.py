"""幫 Unity 遊戲一鍵裝好 BepInEx + XUnity.AutoTranslator（批次版；遊戲翻譯中心會在開遊戲時自動做同樣的事）。

用法：
    python xunity_setup.py <遊戲資料夾或放遊戲的資料夾> ...
    python xunity_setup.py              # 不給參數就用 .env 的 GAME_DIRS（多個用 ; 分隔）
"""
import os
import sys

from games.base import InstallError, listdir
from games.unity import detect, install

HERE = os.path.dirname(os.path.abspath(__file__))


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


def games(paths):
    """參數可以是遊戲資料夾，也可以是放很多遊戲的資料夾（解壓後多包一層也找得到）。"""
    for p in paths:
        if detect(p):
            yield p
            continue
        for d in sorted(listdir(p)):
            sub = os.path.join(p, d)
            if not os.path.isdir(sub):
                continue
            if detect(sub):
                yield sub
            else:
                yield from (i for i in (os.path.join(sub, n) for n in sorted(listdir(sub)))
                            if os.path.isdir(i) and detect(i))


def main(argv):
    sys.stdout.reconfigure(errors="replace")  # 主控台是 cp950 時，日文檔名印不出來也不要當掉
    paths = argv or [p for p in load_env().get("GAME_DIRS", "").split(";") if p]
    if not paths:
        sys.exit("請給遊戲資料夾，或在 .env 設定 GAME_DIRS（參考 .env.example）")
    found = False
    for g in games(paths):
        found = True
        try:
            print(f"{os.path.basename(g)}：{install(g, detect(g))}")
        except InstallError as e:
            print(f"{os.path.basename(g)}：失敗 {e}")
    if not found:
        print("沒找到 Unity 遊戲")


if __name__ == "__main__":
    main(sys.argv[1:])
