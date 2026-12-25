"""遊戲翻譯中心：常駐視窗。偵測開啟的遊戲 → 判斷引擎 → 自動裝翻譯 → 顯示狀態與即時翻譯記錄。

架構：背景執行緒（翻譯伺服器、程序監看、安裝）只把事件丟進佇列，介面執行緒每 200ms 取出處理，
所以任何背景工作都不會卡住視窗，也不會在背景執行緒碰到 Tk。
"""
import functools
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import filedialog, messagebox, ttk

import games
from batch_translate import find_all
from game_server import DEFAULT_PORT, TranslationService, build_job, make_server, stop_local, translate_with_fallback
from settings import load_settings, save_settings
from translator import TranslatorError
from runtime import resource_path
from ui_widgets import tip

log = logging.getLogger(__name__)

LOG_LINES = 400          # 記錄區最多保留幾行，避免長時間開著吃記憶體
POLL_MS = 200
IDLE = "目前沒有在翻譯"
QUEUE_SHOWN = 5          # 排隊清單最多列幾款
STATUS_TEXT = {
    games.READY: ("已翻好，可以玩", "#1a7f37"),
    games.NEEDS_RESTART: ("已裝好，重開遊戲後生效", "#9a6700"),
    games.NOT_INSTALLED: ("還沒安裝翻譯", "#9a6700"),
    games.UNSUPPORTED: ("不能自動翻譯", "#cf222e"),
    "waiting": ("關掉遊戲後自動翻譯", "#9a6700"),
    "queued": ("排隊中", "#57606a"),
    "installing": ("安裝中…", "#0969da"),
    "error": ("安裝失敗", "#cf222e"),
}
GUIDE = """0. 最簡單：按「加入遊戲…」選遊戲的資料夾，就會直接整款翻好，不用先開遊戲。
   選「放很多款遊戲的資料夾」也可以，會一款一款翻。

1. 或是開著這個視窗，直接開遊戲（雙擊遊戲的 exe 就好）。

2. 翻譯中心會自動認出遊戲引擎：
   • Unity：自動裝好並把文字先翻好（幾分鐘），完成後重開遊戲就是中文。
   • RPG Maker MV/MZ、WOLF RPG、Clickteam Fusion：關掉遊戲後會自動整款翻好（幾分鐘到半小時），再開就是中文。
   • 翻好的遊戲之後直接開就好，不用再開翻譯中心。
   • 其他引擎：列表會顯示「不能自動翻譯」，選它可以看原因和替代做法。
   • 不想要翻譯了：選遊戲 →「還原原版」。

3. 換翻譯服務：按「選擇翻譯服務」→ 照步驟拿金鑰或架好本地模型 →「測試連線」→「使用這個服務」，立刻套用。

4. 加入「遊戲資料夾」後，資料夾裡認不出引擎的遊戲也會提醒你。

RPG Maker、Clickteam Fusion 的譯文存在遊戲的 mtt_translation.json，可以直接編輯；
Unity 的譯文存在遊戲的 BepInEx\\Translation\\zh-TW\\Text 資料夾；
WOLF 的譯文存在遊戲的 _mtt_wolf\\translation.json。"""


@dataclass
class Entry:
    game: games.Game
    exe: str = ""
    pids: set = field(default_factory=set)
    status: str = games.NOT_INSTALLED
    detail: str = ""
    progress: str = ""        # 整批翻譯進行中：狀態欄改顯示這個
    step: str = ""            # 翻到哪個階段（引擎用「階段 」開頭的訊息回報）


class Hub:
    def __init__(self, root, settings_path, port=DEFAULT_PORT, watch=True):
        self.root, self.settings_path, self.port = root, settings_path, port
        self.s = load_settings(settings_path)
        self.q = queue.Queue()
        self.entries = {}         # 遊戲資料夾 → Entry
        self.service = None
        self.server = None
        self.watcher = None
        self.translator = None    # 翻譯器子視窗（Toplevel）與它的 App
        self.translator_app = None
        self.closing = False
        self.jobs, self.jobs_lock = set(), threading.Lock()  # 進行中的整批翻譯：關閉時要停下來存檔
        self.todo, self.working = [], False      # 等著整款翻的 Entry（用 jobs_lock 保護）；一次只翻一款
        self.current = None       # 正在整款翻的 Entry
        self._build()
        self._poll()
        threading.Thread(target=self._start_service, name="service-start", daemon=True).start()
        if watch and sys.platform == "win32":
            self._start_watcher()

    # ================================================================ 介面

    def _build(self):
        r = self.root
        r.title(f"遊戲翻譯中心（127.0.0.1:{self.port}）")
        r.geometry("860x740")
        r.minsize(640, 600)
        r.protocol("WM_DELETE_WINDOW", self.close)
        main = ttk.Frame(r, padding=10)
        main.pack(fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x")
        ttk.Label(top, text="翻譯服務：").pack(side="left")
        self.service_lbl = ttk.Label(top, text="啟動中…", foreground="#0969da")
        self.service_lbl.pack(side="left")
        tip(ttk.Button(top, text="使用說明", command=self._show_guide), "怎麼用").pack(side="right")
        tip(ttk.Button(top, text="重新載入設定", command=self._reload),
            "改了 settings.json 後套用（關掉翻譯器時會自動套用）").pack(side="right", padx=4)
        tip(ttk.Button(top, text="開啟翻譯器", command=self._open_translator),
            "翻 MTool 匯出檔、調整併發與批次").pack(side="right")
        tip(ttk.Button(top, text="選擇翻譯服務", command=self._open_picker),
            "本地模型、DeepL、Microsoft…附取得金鑰的步驟").pack(side="right", padx=4)
        self.stats_lbl = ttk.Label(main, text="", foreground="#57606a")
        self.stats_lbl.pack(fill="x", pady=(4, 8))

        prog = ttk.LabelFrame(main, text="翻譯進度", padding=6)
        prog.pack(fill="x", pady=(0, 8))
        self.step_lbl = ttk.Label(prog, text=IDLE, font=("Microsoft JhengHei", 10, "bold"))
        self.step_lbl.pack(fill="x")
        self.bar = ttk.Progressbar(prog, maximum=100)
        self.bar.pack(fill="x", pady=4)
        self.bar_lbl = ttk.Label(prog, text="")
        self.bar_lbl.pack(fill="x")
        self.queue_lbl = ttk.Label(prog, text="", foreground="#57606a", wraplength=800, justify="left")
        self.queue_lbl.pack(fill="x")

        box = ttk.LabelFrame(main, text="偵測到的遊戲", padding=6)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("engine", "status"), height=6, selectmode="browse")
        self.tree.heading("#0", text="遊戲")
        self.tree.heading("engine", text="引擎")
        self.tree.heading("status", text="狀態")
        self.tree.column("#0", width=330)
        self.tree.column("engine", width=220)
        self.tree.column("status", width=200)
        for st, (_, color) in STATUS_TEXT.items():
            self.tree.tag_configure(st, foreground=color)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_detail())
        self.detail_lbl = ttk.Label(box, text="按「加入遊戲…」選遊戲資料夾，或直接開遊戲。", wraplength=800, justify="left")
        self.detail_lbl.pack(fill="x", pady=(6, 4))
        btns = ttk.Frame(box)
        btns.pack(fill="x")
        self.add_btn = tip(ttk.Button(btns, text="加入遊戲…", command=self._add_games),
                           "選遊戲的資料夾，直接裝翻譯並整款翻好（不用先開遊戲）")
        self.install_btn = tip(ttk.Button(btns, text="安裝翻譯", command=self._install_selected),
                               "裝好後要重開遊戲才生效")
        self.restart_btn = tip(ttk.Button(btns, text="重開遊戲", command=self._restart_selected),
                               "關掉遊戲再開（未存檔的進度會消失）")
        self.folder_btn = tip(ttk.Button(btns, text="開啟資料夾", command=self._open_folder), "遊戲所在資料夾")
        self.uninstall_btn = tip(ttk.Button(btns, text="還原原版", command=self._uninstall_selected),
                                 "移除翻譯、恢復原本的遊戲檔；譯文保留，重裝不用重翻")
        for b in (self.add_btn, self.install_btn, self.restart_btn, self.folder_btn, self.uninstall_btn):
            b.pack(side="left", padx=(0, 6))
        self.auto_var = tk.BooleanVar(value=self.s["auto_install"])
        tip(ttk.Checkbutton(btns, text="自動安裝翻譯", variable=self.auto_var, command=self._save_prefs),
            "偵測到支援的遊戲就自動裝").pack(side="right")

        dirs = ttk.Frame(main)
        dirs.pack(fill="x", pady=(8, 0))
        ttk.Label(dirs, text="遊戲資料夾：").pack(side="left")
        self.dirs_lbl = ttk.Label(dirs, text="", foreground="#57606a")
        self.dirs_lbl.pack(side="left", fill="x", expand=True)
        tip(ttk.Button(dirs, text="清除", command=self._clear_dirs), "清除所有遊戲資料夾").pack(side="right")
        tip(ttk.Button(dirs, text="加入…", command=self._add_dir),
            "這些資料夾裡認不出引擎的遊戲也會提醒你").pack(side="right", padx=4)
        self._show_dirs()

        logbox = ttk.LabelFrame(main, text="即時記錄", padding=6)
        logbox.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(logbox, height=10, wrap="none", font=("Microsoft JhengHei", 9), state="disabled")
        sb = ttk.Scrollbar(logbox, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)

        self.hint_lbl = ttk.Label(main, text="", foreground="#0969da")
        self.hint_lbl.pack(side="bottom", fill="x", pady=(6, 0), before=box)     # 先占位置：視窗矮時不會被記錄區擠掉
        self._update_buttons()

    def _show_guide(self):
        win = tk.Toplevel(self.root)
        win.title("使用說明")
        win.transient(self.root)
        ttk.Label(win, text=GUIDE, justify="left", padding=16, wraplength=640).pack()
        ttk.Button(win, text="我知道了", command=win.destroy).pack(pady=(0, 12))

    def _log(self, msg):
        t = self.log_text
        t.configure(state="normal")
        t.insert("end", msg + "\n")
        over = int(t.index("end-1c").split(".")[0]) - LOG_LINES
        if over > 0:
            t.delete("1.0", f"{over + 1}.0")
        t.configure(state="disabled")
        t.see("end")

    def _hint(self, msg):
        self.hint_lbl.configure(text=msg)

    def _show_stats(self):
        st = self.service.stats if self.service else None
        if st:
            self.stats_lbl.configure(text=f"本次：翻譯 {st.translated:,} 句｜重複句直接回 {st.cached:,} 次｜失敗 {st.failed:,} 句")

    # ================================================================ 事件迴圈

    def _poll(self):
        try:
            while True:
                kind, *args = self.q.get_nowait()
                try:
                    getattr(self, "_on_" + kind)(*args)
                except Exception:  # 單一事件處理失敗不能讓整個介面停掉
                    log.exception("event %s failed", kind)
        except queue.Empty:
            pass
        self._show_stats()
        self._poll_id = self.root.after(POLL_MS, self._poll)

    def _on_log(self, msg):
        self._log(msg)

    def _on_service(self, name, error):
        if error:
            self.service_lbl.configure(text=error, foreground="#cf222e")
            self._hint("翻譯伺服器沒啟動：遊戲會改用 Google 翻譯（Unity）或顯示原文（RPG Maker）")
        else:
            self.service_lbl.configure(text=f"{name}（運作中）", foreground="#1a7f37")
            if not self.entries:
                self._hint("按「加入遊戲…」選遊戲資料夾，或開著這個視窗直接開遊戲。")

    def _on_game_start(self, pid, exe, game):
        e = self.entries.get(game.root)
        if not e:
            e = self.entries[game.root] = Entry(game)
            self.tree.insert("", 0, iid=game.root, text=game.name, values=(game.engine, ""))
        e.exe, e.game = exe, game
        e.pids.add(pid)
        if e.status not in (games.NEEDS_RESTART, "queued", "installing", "waiting"):
            e.status, e.detail = games.status_of(game)
        self._log(f"偵測到遊戲：{game.name}（{game.engine}）")
        if e.status == games.NOT_INSTALLED and self.auto_var.get():
            if game.adapter.install_while_running:
                self._install(e)
            else:
                e.status, e.detail = "waiting", "遊戲開著時改不了遊戲檔：關掉遊戲後會自動翻譯整個遊戲。"
                self._log("  " + e.detail)
                self._toast(f"{game.name}：關掉遊戲後自動翻譯", "第一次要翻完整個遊戲，會花幾分鐘")
        elif e.status == games.UNSUPPORTED:
            self._log(f"  不能自動翻譯：{e.detail}")
            self._toast(f"{game.name}：不能自動翻譯", e.detail)
        self._refresh(e, select=True)

    def _add_games(self):
        d = filedialog.askdirectory(parent=self.root, title="選遊戲的資料夾（或放很多款遊戲的資料夾）")
        if d:
            self._hint("正在找遊戲…")
            threading.Thread(target=self._find_games, args=(os.path.normpath(d),), name="find", daemon=True).start()

    def _find_games(self, folder):
        try:
            found = [(g, *games.status_of(g)) for g in find_all([folder])]
        except Exception as ex:
            log.exception("find games failed: %s", folder)
            self.q.put(("log", f"找遊戲時出錯：{type(ex).__name__}: {ex}"))
            found = []
        self.q.put(("found", folder, found))

    def _on_found(self, folder, found):
        if not found:
            self._hint("")
            messagebox.showinfo("加入遊戲", f"這個資料夾裡沒有認得出引擎的遊戲：\n{folder}", parent=self.root)
            return
        todo = [g for g, st, _ in found if st == games.NOT_INSTALLED]
        go = len(todo) < 2 or messagebox.askyesno("加入遊戲", f"找到 {len(found)} 款遊戲，其中 {len(todo)} 款還沒翻。\n"
                                                  "要現在一款一款翻好嗎？（按「否」只加到列表）", parent=self.root)
        for game, status, detail in found:
            e = self.entries.get(game.root)
            if not e:
                e = self.entries[game.root] = Entry(game, status=status, detail=detail)
                self.tree.insert("", "end", iid=game.root, text=game.name, values=(game.engine, ""))
            if go and e.status in (games.NOT_INSTALLED, "error"):
                if e.pids and not game.adapter.install_while_running:
                    e.status, e.detail = "waiting", "遊戲開著時改不了遊戲檔：關掉遊戲後會自動翻譯整個遊戲。"
                else:
                    self._install(e)
            self._refresh(e, select=True)

    def _on_game_exit(self, pid, game):
        e = self.entries.get(game.root)
        if not e:
            return
        e.pids.discard(pid)
        if not e.pids:
            self._log(f"遊戲已關閉：{game.name}")
            if e.status == games.NEEDS_RESTART:  # 關掉了：下次開就生效
                e.status, e.detail = games.status_of(e.game)
            elif e.status == "waiting":
                self._install(e)
        self._refresh(e)

    def _on_stage(self, root_dir, status, detail):
        e = self.entries[root_dir]
        e.status, e.detail = status, detail
        self._log(f"  {e.game.name}：{detail}")
        if status == "installing":
            self.current = e
        elif status == "waiting" and not e.pids:      # 事件排隊時遊戲剛好關了
            self._install(e)
        self._show_work()
        self._refresh(e)

    def _on_step(self, root_dir, step):
        self.entries[root_dir].step = step
        self._show_work()

    def _on_busy(self, root_dir, text):
        """沒有百分比的工作（載入模型、寫檔）：進度條來回跑表示還活著。"""
        e = self.entries[root_dir]
        self.bar.configure(mode="indeterminate")
        self.bar.start(15)
        e.progress = "準備翻譯中…"
        self.bar_lbl.configure(text=text)
        self._refresh(e)

    def _on_progress(self, root_dir, done, total, eta):
        e = self.entries[root_dir]
        pct = done / total * 100 if total else 100
        self.bar.stop()
        self.bar.configure(mode="determinate", value=pct)
        left = f"，約剩 {eta / 60:.0f} 分鐘" if eta and eta >= 60 else ""
        e.progress = f"翻譯中 {pct:.0f}%"
        self.bar_lbl.configure(text=f"{done:,} / {total:,} 行（{pct:.0f}%）{left}")
        self._refresh(e)

    def _show_work(self, idle=IDLE):
        """上方的「翻譯進度」：正在翻哪款、哪個階段，後面排了哪些。"""
        e = self.current
        self.step_lbl.configure(text=f"正在翻：{e.game.name[:30]}　{e.step}" if e else idle)
        with self.jobs_lock:
            names = [t.game.name[:30] for t in self.todo]
        more = f"　…還有 {len(names) - QUEUE_SHOWN} 款" if len(names) > QUEUE_SHOWN else ""
        text = "　".join(f"{i}. {n}" for i, n in enumerate(names[:QUEUE_SHOWN], 1))
        self.queue_lbl.configure(text=f"排隊中（{len(names)} 款）：{text}{more}" if names else "")

    def _end_work(self, e, result):
        if e is not self.current:
            return
        self.current, e.progress, e.step = None, "", ""
        self.bar.stop()
        self.bar.configure(mode="determinate", value=0)
        self.bar_lbl.configure(text="")
        self._show_work(f"{IDLE}（上一款：{e.game.name[:30]}，{result}）")

    def _on_installed(self, root_dir, msg, error):
        e = self.entries[root_dir]
        self._end_work(e, "失敗" if error else "已翻好")
        if error:
            e.status, e.detail = "error", error
            self._log(f"  安裝失敗：{error}")
            self._toast(f"{e.game.name}：安裝失敗", error)
        else:
            running = bool(e.pids)
            e.status = games.NEEDS_RESTART if running else games.READY
            e.detail = msg + ("。關掉遊戲重開後就是中文。" if running else "。開遊戲就是中文。")
            self._log(f"  安裝{msg}")
            if running:
                self._toast(f"{e.game.name}：翻譯已裝好", "重開遊戲後就是中文")
        self._refresh(e)

    # ================================================================ 遊戲列表

    def _refresh(self, e, select=False):
        label = e.progress or STATUS_TEXT[e.status][0]
        running = "（執行中）" if e.pids else ""
        self.tree.item(e.game.root, values=(e.game.engine, label + running), tags=(e.status,))
        if select:
            self.tree.selection_set(e.game.root)
            self.tree.see(e.game.root)
        self._show_detail()

    def _selected(self):
        sel = self.tree.selection()
        return self.entries.get(sel[0]) if sel else None

    def _show_detail(self):
        e = self._selected()
        if e:
            self.detail_lbl.configure(text=f"{e.game.root}\n{e.detail}")
            self._hint({games.READY: "翻譯已就緒：遊戲裡出現日文會自動換成中文。",
                        games.NEEDS_RESTART: "下一步：關掉遊戲重開（或按「重開遊戲」）。",
                        games.NOT_INSTALLED: "下一步：按「安裝翻譯」，裝好後重開遊戲。",
                        games.UNSUPPORTED: "這款不能自動翻譯，詳細原因在上面。",
                        "waiting": "關掉遊戲後會自動開始翻譯。",
                        "queued": "排隊中：前一款翻完會自動開始。",
                        "installing": "安裝中，第一次要下載套件會比較久…",
                        "error": "安裝失敗，原因在上面；修正後可以再按「安裝翻譯」。"}[e.status])
        self._update_buttons()

    def _update_buttons(self):
        e = self._selected()
        locked = bool(e) and bool(e.pids) and not e.game.adapter.install_while_running  # 遊戲開著改不了檔
        can_install = bool(e) and e.status in (games.NOT_INSTALLED, "error") and not locked
        self.install_btn.configure(state="normal" if can_install else "disabled")
        can_undo = bool(e) and e.status not in ("queued", "installing") and not locked and e.game.adapter.can_uninstall(e.game)
        self.uninstall_btn.configure(state="normal" if can_undo else "disabled")
        self.restart_btn.configure(state="normal" if e and e.exe else "disabled")
        self.folder_btn.configure(state="normal" if e else "disabled")

    def _install(self, e):
        self._log(f"  自動安裝翻譯：{e.game.name}")
        if not e.game.adapter.needs_translator:
            e.status, e.detail = "installing", "安裝中…"
            threading.Thread(target=self._run_install, args=(e,), name="install", daemon=True).start()
            return
        e.status, e.detail = "queued", "排隊中：前一款翻完會自動開始。"
        with self.jobs_lock:
            self.todo.append(e)
            start, self.working = not self.working, True
        if start:
            threading.Thread(target=self._work, name="install", daemon=True).start()
        self._show_work()

    def _work(self):
        """背景執行緒：照加入的順序一款一款翻；全部翻完才關本地模型，中間不用重新載入。"""
        while True:
            with self.jobs_lock:
                e = self.todo.pop(0) if self.todo and not self.closing else None
            if e is None:
                stop_local()
                with self.jobs_lock:
                    if self.closing or not self.todo:      # 關模型時又有人加入：回去繼續
                        self.working = False
                        return
                continue
            if e.pids and not e.game.adapter.install_while_running:      # 排隊時把遊戲打開了
                self.q.put(("stage", e.game.root, "waiting", "遊戲開著時改不了遊戲檔：關掉遊戲後會自動翻譯整個遊戲。"))
                continue
            self.q.put(("stage", e.game.root, "installing", "開始翻譯"))
            self._run_install(e, translate=functools.partial(self._bulk_translate, e.game.root))

    def _run_install(self, e, **extra):
        q, game = self.q, e.game

        def say(m):
            q.put(("log", "  " + m))
            if m.startswith("階段 "):
                q.put(("step", game.root, m))
        try:
            msg, err = game.adapter.install(game, log=say, **extra), None
        except (games.InstallError, TranslatorError) as ex:
            msg, err = "", str(ex)
        except Exception as ex:  # 沒預料到的錯誤：記錄完整原因，介面顯示一行
            log.exception("install failed: %s", game.root)
            msg, err = "", f"程式錯誤：{type(ex).__name__}: {ex}（詳情在 logs/mtool-translate.log）"
        q.put(("installed", game.root, msg, err))

    def _bulk_translate(self, root_dir, lines, out_path, say, glossary=None):
        """整批翻譯（背景執行緒呼叫）：免費服務優先接力、最後本地模型；每 5 秒回報一次進度。關翻譯中心時會停下來並存檔。"""
        last = [0.0]
        self.q.put(("busy", root_dir, "準備翻譯服務中，第一次載入本地模型可能要幾分鐘"))

        def progress(p):
            now = time.monotonic()
            self.q.put(("progress", root_dir, p.done, p.total, p.eta))
            if now - last[0] >= 5 or p.done >= p.total:
                last[0] = now
                left = f"，約剩 {p.eta / 60:.0f} 分鐘" if p.eta else ""
                say(f"翻譯中：{p.done:,} / {p.total:,} 行（{p.percent:.0f}%）{left}")

        def start(job):
            job.on_progress = progress
            with self.jobs_lock:
                self.jobs.add(job)
                if self.closing:  # 關閉中才輪到下一個服務：直接停，不再開始
                    job.stop()

        def end(job):
            with self.jobs_lock:
                self.jobs.discard(job)
        try:
            return translate_with_fallback(load_settings(self.settings_path), lines, out_path, say, start, end, glossary,
                                           keep_local=True)
        finally:
            self.q.put(("busy", root_dir, "整理譯文、寫進遊戲檔中"))

    def _uninstall_selected(self):
        e = self._selected()
        if not e or not messagebox.askyesno("還原原版", f"移除「{e.game.name}」的翻譯，恢復原本的遊戲檔？\n"
                                            "譯文會保留，之後重新安裝不用重翻。", parent=self.root):
            return
        e.status, e.detail = "installing", "還原中…"
        self._refresh(e)
        q, game = self.q, e.game

        def work():
            try:
                msg, err = game.adapter.uninstall(game, log=lambda m: q.put(("log", "  " + m))), None
            except games.InstallError as ex:
                msg, err = "", str(ex)
            except Exception as ex:
                log.exception("uninstall failed: %s", game.root)
                msg, err = "", f"程式錯誤：{type(ex).__name__}: {ex}（詳情在 logs/mtool-translate.log）"
            q.put(("uninstalled", game.root, msg, err))

        threading.Thread(target=work, name="uninstall", daemon=True).start()

    def _on_uninstalled(self, root_dir, msg, error):
        e = self.entries[root_dir]
        e.status, e.detail = games.status_of(e.game)
        if error:
            e.status, e.detail = "error", error
        self._log(f"  還原{'失敗：' + error if error else '：' + msg}（{e.game.name}）")
        self._refresh(e)

    def _install_selected(self):
        e = self._selected()
        if e:
            self._install(e)
            self._refresh(e)

    def _restart_selected(self):
        e = self._selected()
        if not e or not e.exe:
            return
        if e.pids and not messagebox.askyesno("重開遊戲", f"要關掉「{e.game.name}」再重開嗎？\n未存檔的進度會消失。",
                                              parent=self.root):
            return
        for pid in list(e.pids):
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.root.after(1500, lambda: self._launch(e.exe))

    def _launch(self, exe):
        try:
            subprocess.Popen([exe], cwd=os.path.dirname(exe))
        except OSError as ex:
            messagebox.showerror("開不了遊戲", str(ex), parent=self.root)

    def _open_folder(self):
        e = self._selected()
        if e:
            os.startfile(e.game.root)

    def _toast(self, title, body):
        """右下角小通知，6 秒後消失；不搶遊戲的鍵盤焦點。"""
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        frm = tk.Frame(w, bg="#24292f", padx=14, pady=10)
        frm.pack()
        tk.Label(frm, text=title, fg="white", bg="#24292f", font=("Microsoft JhengHei", 10, "bold")).pack(anchor="w")
        tk.Label(frm, text=body, fg="#d0d7de", bg="#24292f", wraplength=360, justify="left",
                 font=("Microsoft JhengHei", 9)).pack(anchor="w")
        w.update_idletasks()
        x = w.winfo_screenwidth() - w.winfo_width() - 24
        y = w.winfo_screenheight() - w.winfo_height() - 72
        w.geometry(f"+{x}+{y}")
        w.bind("<Button-1>", lambda ev: w.destroy())
        w.after(6000, w.destroy)

    # ================================================================ 設定

    def _show_dirs(self):
        d = self.s["game_dirs"]
        self.dirs_lbl.configure(text="；".join(d) if d else "（沒設定：只認得出明確的引擎）")

    def _add_dir(self):
        d = filedialog.askdirectory(parent=self.root, title="選擇放遊戲的資料夾")
        if d and os.path.normpath(d) not in self.s["game_dirs"]:
            self.s["game_dirs"].append(os.path.normpath(d))
            self._save_prefs()
            self._show_dirs()

    def _clear_dirs(self):
        self.s["game_dirs"] = []
        self._save_prefs()
        self._show_dirs()

    def _save_prefs(self):
        """只更新翻譯中心自己的設定：先重讀檔案，避免蓋掉翻譯器那邊剛存的服務與金鑰。"""
        self.s["auto_install"] = self.auto_var.get()
        fresh = load_settings(self.settings_path)
        fresh.update(game_dirs=self.s["game_dirs"], auto_install=self.s["auto_install"])
        try:
            save_settings(self.settings_path, fresh)
        except OSError as ex:
            self._log(f"設定存檔失敗：{ex}")

    def _open_translator(self):
        """翻譯器當子視窗開在翻譯中心裡；關掉時自動套用新的翻譯服務設定。"""
        if self.translator is not None and self.translator.winfo_exists():
            self.translator.deiconify()
            self.translator.lift()
            return
        from app import App  # 用到才載入：翻譯中心平常不需要翻譯器的介面
        top = tk.Toplevel(self.root)
        self.translator, self.translator_app = top, App(top, self.settings_path, on_open_hub=self._show)

        def on_destroy(e):
            if e.widget is top and not self.closing:
                self._reload()
        top.bind("<Destroy>", on_destroy, add="+")

    def _open_picker(self):
        if self.translator is not None and self.translator.winfo_exists():
            # 翻譯器關閉時會存自己的設定，兩邊同時改會互相蓋掉：開著就在翻譯器裡改
            messagebox.showinfo("選擇翻譯服務", "翻譯器開著：請直接在翻譯器裡換服務，關掉翻譯器就會套用。", parent=self.root)
            self._open_translator()
            return
        from service_picker import ServicePicker
        ServicePicker(self.root, self.settings_path, on_saved=lambda p: self._reload())

    def _show(self):
        self.root.deiconify()
        self.root.lift()

    def _reload(self):
        self.service_lbl.configure(text="重新載入中…", foreground="#0969da")
        threading.Thread(target=self._start_service, name="service-reload", daemon=True).start()

    # ================================================================ 背景工作

    def _start_service(self):
        q = self.q
        try:
            s = load_settings(self.settings_path)
            if s["local_only"] and not self.service:
                # 即時翻譯會送到線上服務：只用本地模型時不開，遊戲裡沒預翻到的句子顯示原文
                q.put(("service", "只用本地模型，不連線上服務", ""))
                return
            job, name = build_job(s, lambda m: q.put(("log", m)))
            if self.service:
                self.service.set_job(job, name)
            else:
                self.service = TranslationService(job, name, lambda m: q.put(("log", m)))
                self.server = make_server(self.service, self.port)
                threading.Thread(target=self.server.serve_forever, name="server", daemon=True).start()
            q.put(("service", name, ""))
        except OSError as ex:
            q.put(("service", "", f"無法啟動（port {self.port} 被占用，可能已經開了另一個翻譯中心）：{ex}"))
        except Exception as ex:
            log.exception("service start failed")
            q.put(("service", "", f"無法啟動：{ex}"))

    def _start_watcher(self):
        from games.procwatch import GameWatcher
        q = self.q
        try:
            self.watcher = GameWatcher(lambda exe: games.find_game(exe, self.s["game_dirs"]),
                                       lambda pid, exe, g: q.put(("game_start", pid, exe, g)),
                                       lambda pid, g: q.put(("game_exit", pid, g)))
            self.watcher.start()
        except OSError as ex:
            self._log(f"沒辦法監看遊戲啟動：{ex}")

    def close(self):
        self.closing = True  # 先設：關翻譯器子視窗時不要觸發重新載入
        if self.translator is not None and self.translator.winfo_exists():
            self.translator_app._on_close()  # 翻譯中的工作先問要不要停止，停止後存檔才關
            if self.translator.winfo_exists():
                if self.translator_app.closing:  # 正在停止、存檔：等它關掉再關翻譯中心
                    self.root.after(300, self.close)
                else:  # 使用者選擇不關
                    self.closing = False
                return
        self.root.after_cancel(self._poll_id)
        with self.jobs_lock:
            for job in self.jobs:
                job.stop()  # ponytail: 不等它收尾；已翻好的每幾秒就存檔，最多少存最後幾秒
        if "local_model" in sys.modules:  # 有用過本地模型：關掉背景的模型伺服器，釋放顯示記憶體
            sys.modules["local_model"].SERVER.stop()
        if self.watcher:
            self.watcher.stop()
        if self.server:
            srv = self.server
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()
        if self.service:
            self.service.close()
        self.root.destroy()


def run(settings_path, port=DEFAULT_PORT):
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    try:
        root.iconbitmap(default=resource_path(os.path.join("assets", "app.ico")))
    except tk.TclError:
        pass
    Hub(root, settings_path, port)
    root.mainloop()
