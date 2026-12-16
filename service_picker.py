"""選翻譯服務的視窗：依類別列出服務，附上取得金鑰／架設本地模型的步驟，填好、測試、套用。

服務清單、說明、步驟都來自 translator.PROVIDERS，新增服務不用改這裡。
"""
import logging
import os
import queue
import shutil
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, ttk

from settings import load_settings, save_settings
from translator import CATEGORIES, CATEGORY_HELP, LANGS, PROVIDER_BY_ID, PROVIDERS, TranslatorError, make_engine, probe
from ui_widgets import cjk_wrap, tip

import local_model

log = logging.getLogger(__name__)

TEST_SENTENCE = "こんにちは、世界！"
ADVICE = ("不知道選哪個：用預設的 Google 就好。翻 WOLF 這類要整批翻的遊戲時，會照「選的服務 → 有填金鑰的 DeepL／Microsoft "
          "→ Google → 本地模型」接力，額度用完或被擋就換下一個。")
NO_LOCAL = "不用本地模型"


def _free_text(folder):
    """「D 槽剩 387 GB」；資料夾還不存在就往上找存在的那層。"""
    while folder and not os.path.isdir(folder):
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    try:
        return f"{os.path.splitdrive(folder)[0] or folder} 剩 {shutil.disk_usage(folder).free / 1e9:.0f} GB"
    except OSError:
        return "位置不存在"


def show_steps(parent, provider):
    """單獨顯示某個服務的設定步驟（給翻譯器的「申請步驟」按鈕用）。"""
    win = tk.Toplevel(parent)
    win.title(f"{provider.name}：設定步驟")
    win.transient(parent)
    frame = ttk.Frame(win, padding=14)
    frame.pack(fill="both", expand=True)
    _fill_steps(frame, provider)
    ttk.Button(frame, text="關閉", command=win.destroy).pack(anchor="e", pady=(10, 0))
    return win


def _fill_steps(frame, provider):
    for w in frame.winfo_children():
        w.destroy()
    steps = provider.steps or ("不用額外設定，直接按「測試連線」。",)
    for i, step in enumerate(steps, 1):
        ttk.Label(frame, text=cjk_wrap(f"{i}. {step}"), justify="left", wraplength=520).pack(anchor="w", pady=1)
    if provider.link:
        tip(ttk.Button(frame, text="打開網頁", command=lambda: webbrowser.open(provider.link)),
            provider.link).pack(anchor="w", pady=(6, 0))


class ServicePicker:
    """on_saved(provider) 在按「使用這個服務」存檔後呼叫。"""

    def __init__(self, parent, settings_path, on_saved=None):
        self.settings_path, self.on_saved = settings_path, on_saved
        self.s = load_settings(settings_path)
        self.q = queue.Queue()
        self.busy = False
        self.win = win = tk.Toplevel(parent)
        win.title("選擇翻譯服務")
        win.transient(parent)
        win.geometry("860x730")
        main = ttk.Frame(win, padding=10)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text=cjk_wrap(ADVICE), foreground="#0969da", justify="left", wraplength=820).pack(fill="x", pady=(0, 8))
        body = ttk.Frame(main)
        body.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(body, show="tree", selectmode="browse", height=18)
        self.tree.column("#0", width=220)
        for c in CATEGORIES:
            self.tree.insert("", "end", iid="cat:" + c, text=c, open=True)
            for p in PROVIDERS:
                if p.category == c:
                    self.tree.insert("cat:" + c, "end", iid=p.id, text=p.name)
        self.tree.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())

        right = ttk.Frame(body, padding=(14, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)
        self.title_lbl = ttk.Label(right, font=("TkDefaultFont", 12, "bold"))
        self.title_lbl.pack(anchor="w")
        self.help_lbl = ttk.Label(right, foreground="#57606a", justify="left", wraplength=560)
        self.help_lbl.pack(anchor="w", pady=(2, 8))
        self.steps = ttk.LabelFrame(right, text="怎麼設定", padding=8)
        self.steps.pack(fill="x")

        form = ttk.Frame(right)
        form.pack(fill="x", pady=(10, 0))
        form.columnconfigure(1, weight=1)
        self.url_var, self.key_var, self.model_var = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.rows = {}
        for name, label, var, hint in (
                ("url", "API 位址", self.url_var, "選服務時會帶入預設值，通常不用改。"),
                ("key", "API Key", self.key_var, "照上面的步驟拿到後貼上（Ctrl+V）。只存在這台電腦的 settings.json。"),
                ("model", "模型", self.model_var, "可以直接輸入，或按「取得模型清單」後從下拉選單選。")):
            lbl = tip(ttk.Label(form, text=label), hint)
            ent = (ttk.Combobox(form, textvariable=var) if name == "model"
                   else ttk.Entry(form, textvariable=var, show="•" if name == "key" else ""))
            tip(ent, hint)
            self.rows[name] = (lbl, ent)
        self.models_btn = tip(ttk.Button(form, text="取得模型清單", command=self._fetch_models),
                              "向服務查詢可用的模型")
        for i, name in enumerate(("url", "key", "model")):
            lbl, ent = self.rows[name]
            lbl.grid(row=i, column=0, sticky="w", pady=3)
            ent.grid(row=i, column=1, sticky="ew", pady=3, padx=(6, 0))
        self.models_btn.grid(row=2, column=2, padx=(6, 0))

        self.status_lbl = ttk.Label(right, text="", justify="left", wraplength=560)
        self.status_lbl.pack(anchor="w", pady=(10, 0))
        self._build_local(main)
        btns = ttk.Frame(main)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right")
        tip(ttk.Button(btns, text="使用這個服務", command=self._save),
            "存檔並立刻套用到翻譯中心").pack(side="right", padx=6)
        self.test_btn = tip(ttk.Button(btns, text="測試連線", command=self._test),
                            f"實際翻一句「{TEST_SENTENCE}」確認設定正確")
        self.test_btn.pack(side="right")

        self.provider = None
        current = self.s["provider"] if self.s["provider"] in PROVIDER_BY_ID else "google"
        self.tree.selection_set(current)
        self.tree.see(current)
        self._on_select()
        self._poll()

    def _build_local(self, parent):
        box = ttk.LabelFrame(parent, text="接力與本地模型（整批翻譯用）", padding=8)
        box.pack(fill="x", pady=(8, 0))
        self.chain_var = tk.BooleanVar(value=self.s["auto_chain"])
        tip(ttk.Checkbutton(box, text="額度用完或被擋時自動換下一個服務", variable=self.chain_var),
            "關掉就只用上面選的服務").grid(row=0, column=0, columnspan=3, sticky="w")
        names = [NO_LOCAL] + [m.name for m in local_model.MODELS]
        cur = local_model.MODEL_BY_ID.get(self.s["local_model"])
        self.local_var = tk.StringVar(value=cur.name if cur else NO_LOCAL)
        ttk.Label(box, text="最後接手的本地模型").grid(row=1, column=0, sticky="w", pady=(6, 0))
        combo = tip(ttk.Combobox(box, textvariable=self.local_var, values=names, state="readonly", width=40),
                    "第一次用到時自動下載模型與 llama.cpp（Vulkan，AMD／NVIDIA 顯卡都能用），用完自動關掉")
        combo.grid(row=1, column=1, sticky="w", padx=6, pady=(6, 0))
        combo.bind("<<ComboboxSelected>>", lambda e: self._show_local())
        self.bench_btn = tip(ttk.Button(box, text="實測速度", command=self._bench),
                             "用這台電腦翻 48 句量速度；沒下載過會先下載模型")
        self.bench_btn.grid(row=1, column=2, pady=(6, 0))
        self.local_info = ttk.Label(box, foreground="#57606a", justify="left", wraplength=800)
        self.local_info.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        hint = "模型與 llama.cpp 下載到這裡，一個模型 1.5～8 GB。換位置後已下載的模型要自己搬過去，不然會重新下載"
        tip(ttk.Label(box, text="存放位置"), hint).grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.dir_var = tk.StringVar(value=self.s["model_dir"] or local_model.cache_dir())
        tip(ttk.Entry(box, textvariable=self.dir_var, state="readonly"), hint).grid(
            row=3, column=1, sticky="ew", padx=6, pady=(6, 0))
        tip(ttk.Button(box, text="選擇資料夾…", command=self._pick_dir), "C 槽不夠就選其他磁碟").grid(
            row=3, column=2, pady=(6, 0))
        self.only_var = tk.BooleanVar(value=self.s["local_only"])
        tip(ttk.Checkbutton(box, text="整批翻譯只用本地模型", variable=self.only_var),
            "不送任何線上服務，品質通常比免費服務好；要先選一個本地模型").grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        box.columnconfigure(1, weight=1)
        self._show_local()

    def _pick_dir(self):
        d = filedialog.askdirectory(parent=self.win, initialdir=self.dir_var.get(), title="本地模型存放位置")
        if d:
            self.dir_var.set(os.path.normpath(d))
            self._show_local()

    def _model_dir(self):
        d = self.dir_var.get()
        return "" if os.path.normcase(d) == os.path.normcase(local_model.cache_dir()) else d

    def _local(self):
        return next((m for m in local_model.MODELS if m.name == self.local_var.get()), None)

    def _show_local(self):
        m = self._local()
        self.bench_btn.configure(state="normal" if m else "disabled")
        if not m:
            self.local_info.configure(text="免費服務都不能用時，沒翻成的行保留原文。")
            return
        size = f"下載約 {m.size / 1e9:.1f} GB（{_free_text(self.dir_var.get())}）"
        self.local_info.configure(text=cjk_wrap(
            f"{local_model.speed_text(m, self.s['local_speed'].get(m.id))}。{size}。{m.note}"))

    def _bench(self):
        m = self._local()
        if not m or self.busy:
            return
        self.busy = True
        self._status(f"實測 {m.name} 中（第一次要先下載 {m.size / 1e9:.1f} GB，請稍候）…", "#0969da")
        say = lambda msg: self.q.put(("note", msg, None))
        root = self._model_dir()

        def work():
            try:
                self.q.put(("bench", (m.id, local_model.measure(m, self.s["tgt_lang"], say, root)), None))
            except TranslatorError as e:
                self.q.put(("bench", None, str(e)))
            except Exception as e:
                log.exception("local model benchmark failed")
                self.q.put(("bench", None, f"{type(e).__name__}: {e}"))
            finally:
                local_model.SERVER.stop()
        threading.Thread(target=work, name="picker-bench", daemon=True).start()

    # ---------------------------------------------------------------- 選擇與欄位

    def _on_select(self):
        sel = self.tree.selection()
        if not sel:
            return
        if sel[0].startswith("cat:"):  # 點到類別：顯示類別說明，選第一個服務
            first = self.tree.get_children(sel[0])[0]
            self.tree.selection_set(first)
            return
        self._store()
        p = self.provider = PROVIDER_BY_ID[sel[0]]
        saved = self.s["per_provider"].get(p.id, {})
        self.url_var.set(saved.get("base_url") or p.base_url)
        self.key_var.set(saved.get("api_key", ""))
        self.model_var.set(saved.get("model") or p.model)
        self.rows["model"][1]["values"] = ()
        self.title_lbl.configure(text=p.name)
        self.help_lbl.configure(text=cjk_wrap(f"{p.help}\n（{p.category}：{CATEGORY_HELP[p.category]}）"))
        self.rows["key"][0].configure(text=p.key_label)
        self.rows["key"][1].configure(show="" if p.kind == "mymemory" else "•")
        for name, (lbl, ent) in self.rows.items():
            ent.configure(state="normal" if name in p.fields else "disabled")
        self.models_btn.configure(state="normal" if "model" in p.fields else "disabled")
        _fill_steps(self.steps, p)
        self.status_lbl.configure(text="")

    def _store(self):
        """目前服務的欄位記回設定（切換服務時不弄丟已填的金鑰）；併發與批次保留原值。"""
        if self.provider:
            old = self.s["per_provider"].get(self.provider.id, {})
            self.s["per_provider"][self.provider.id] = {
                **old, "base_url": self.url_var.get().strip(), "api_key": self.key_var.get().strip(),
                "model": self.model_var.get().strip()}

    def _engine(self):
        p = self.provider
        return make_engine(p, self.url_var.get().strip(), self.key_var.get().strip(), self.model_var.get().strip(),
                           self.s["src_lang"], self.s["tgt_lang"])

    # ---------------------------------------------------------------- 背景工作（不卡畫面）

    def _bg(self, fn, kind):
        if self.busy:
            return
        try:
            eng = self._engine()
        except TranslatorError as e:
            self._status(f"設定不完整：{e}", "#cf222e")
            return
        self.busy = True
        self._status("連線中…", "#0969da")

        def work():
            try:
                self.q.put((kind, fn(eng), None))
            except TranslatorError as e:
                self.q.put((kind, None, str(e)))
            except Exception as e:
                log.exception("service picker: %s failed", kind)
                self.q.put((kind, None, f"{type(e).__name__}: {e}"))
        threading.Thread(target=work, name="picker-" + kind, daemon=True).start()

    def _poll(self):
        try:
            kind, result, err = self.q.get_nowait()
        except queue.Empty:
            pass
        else:
            if kind != "note":
                self.busy = False
            if kind == "note":  # 下載進度等中途訊息
                self._status(result, "#0969da")
            elif err:
                self._status(f"失敗：{err}", "#cf222e")
            elif kind == "bench":
                mid, speed = result
                self.s["local_speed"][mid] = speed
                self._show_local()
                self._status(f"實測完成：每分鐘約 {speed:,} 行", "#1a7f37")
            elif kind == "test":
                self._status(f"成功：{TEST_SENTENCE} → {result}", "#1a7f37")
            else:
                self.rows["model"][1]["values"] = result
                self._status(f"找到 {len(result)} 個模型，從「模型」下拉選單選一個", "#1a7f37")
        try:
            self.win.after(150, self._poll)
        except tk.TclError:  # 視窗已關
            pass

    def _test(self):
        tgt = LANGS.get(self.s["tgt_lang"], self.s["tgt_lang"])
        self._bg(lambda eng: probe(eng, TEST_SENTENCE, tgt)[:120], "test")

    def _fetch_models(self):
        self._bg(lambda eng: eng.list_models(), "models")

    def _status(self, text, color):
        self.status_lbl.configure(text=cjk_wrap(text), foreground=color)

    def _save(self):
        self._store()
        s = load_settings(self.settings_path)  # 重讀：只改服務相關欄位，不蓋掉其他地方存的設定
        s["provider"] = self.provider.id
        s["per_provider"].update(self.s["per_provider"])  # 這次填過的每個服務都留著，下次切換不用重填
        m = self._local()
        s["auto_chain"], s["local_model"], s["model_dir"] = self.chain_var.get(), m.id if m else "", self._model_dir()
        s["local_only"] = self.only_var.get() and bool(m)
        s["local_speed"].update(self.s["local_speed"])
        try:
            save_settings(self.settings_path, s)
        except OSError as e:
            self._status(f"存檔失敗：{e}", "#cf222e")
            return
        self.win.destroy()
        if self.on_saved:
            self.on_saved(self.provider)
