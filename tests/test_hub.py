import gc
import json
import logging
import os
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

import games
import hub
from tests.test_games import fake_rpgmaker

logging.disable(logging.CRITICAL)


class HubTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"沒有可用的視窗環境：{e}")
        self.root.withdraw()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.settings_path = os.path.join(self.d, "settings.json")
        self.hub = hub.Hub(self.root, self.settings_path, port=0, watch=False)  # 預設 Google：不連網測試
        self.wait(lambda: self.hub.service is not None)

    def tearDown(self):
        gc.collect()  # Tk 變數要在主執行緒回收；留到背景執行緒觸發回收會卡住 Tcl
        try:
            alive = self.root.winfo_exists()
        except tk.TclError:  # 測試裡已經關掉了
            alive = False
        if alive:
            self.hub.close()

    def wait(self, cond, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if cond():
                return
            time.sleep(0.02)
        self.fail("timeout")

    def test_detected_game_is_auto_installed_then_ready_after_exit(self):
        exe, web = fake_rpgmaker(os.path.join(self.d, "MyGame"))
        game = games.find_game(exe)
        for attr, v in (("install_while_running", True), ("needs_translator", False)):  # 像 Unity：開著也能裝
            p = mock.patch.object(type(game.adapter), attr, v)
            p.start()
            self.addCleanup(p.stop)
        self.hub.q.put(("game_start", 42, exe, game))
        self.wait(lambda: self.hub.entries.get(game.root) and self.hub.entries[game.root].status == games.NEEDS_RESTART)
        self.assertTrue(game.adapter.is_installed(game))
        self.assertIn("重開", self.hub.hint_lbl.cget("text"))
        self.assertEqual(str(self.hub.restart_btn.cget("state")), "normal")
        self.hub.q.put(("game_exit", 42, game))
        self.wait(lambda: self.hub.entries[game.root].status == games.READY)

    def test_locked_game_installs_after_exit_with_bulk_translation_and_can_be_undone(self):
        root = os.path.join(self.d, "Wolf")
        os.makedirs(os.path.join(root, "Data"))
        open(os.path.join(root, "Data", "BasicData.wolf"), "wb").close()
        exe = os.path.join(root, "Game.exe")
        open(exe, "wb").close()
        game = games.find_game(exe)
        calls = []

        def fake_install(g, log=print, translate=None):
            calls.append(translate)
            return "已翻譯 1 處文字"
        with mock.patch.object(game.adapter, "install", fake_install), \
                mock.patch.object(game.adapter, "can_uninstall", lambda g: True), \
                mock.patch.object(game.adapter, "uninstall", lambda g, log=print: "已還原"):
            self.hub.q.put(("game_start", 9, exe, game))
            self.wait(lambda: game.root in self.hub.entries)
            e = self.hub.entries[game.root]
            self.assertEqual(e.status, "waiting")             # 遊戲開著：不動檔案
            self.assertEqual(calls, [])
            self.hub.tree.selection_set(game.root)
            self.hub._show_detail()
            self.assertEqual(str(self.hub.install_btn.cget("state")), "disabled")
            self.hub.q.put(("game_exit", 9, game))
            self.wait(lambda: calls)                           # 關掉後自動安裝，並拿到整批翻譯功能
            self.assertEqual(calls[0], self.hub._bulk_translate)
            self.wait(lambda: e.status != "installing")
            self.assertEqual(str(self.hub.uninstall_btn.cget("state")), "normal")
            with mock.patch.object(hub.messagebox, "askyesno", lambda *a, **k: True):
                self.hub._uninstall_selected()
            self.wait(lambda: "已還原" in self.hub.log_text.get("1.0", "end"))

    def test_unsupported_game_is_reported(self):
        exe = os.path.join(self.d, "games", "Mystery", "Gohousi.exe")
        os.makedirs(os.path.dirname(exe))
        open(exe, "wb").close()
        game = games.find_game(exe, [os.path.join(self.d, "games")])
        self.hub.q.put(("game_start", 7, exe, game))
        self.wait(lambda: game.root in self.hub.entries)
        e = self.hub.entries[game.root]
        self.assertEqual(e.status, games.UNSUPPORTED)
        self.assertIn("LunaTranslator", self.hub.detail_lbl.cget("text"))
        self.assertEqual(str(self.hub.install_btn.cget("state")), "disabled")

    def test_prefs_saved_without_touching_translator_settings(self):
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "provider": "deepl", "per_provider": {"deepl": {"api_key": "k:fx"}}}, f)
        self.hub.s["game_dirs"].append(self.d)
        self.hub.auto_var.set(False)
        self.hub._save_prefs()
        with open(self.settings_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual((saved["provider"], saved["per_provider"]["deepl"]["api_key"]), ("deepl", "k:fx"))
        self.assertEqual((saved["game_dirs"], saved["auto_install"]), ([self.d], False))

    def open_translator(self):
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"guide_seen": True}, f)  # 不跳使用說明
        self.hub._open_translator()
        return self.hub.translator

    def test_translator_is_a_subwindow_and_settings_reapply_on_close(self):
        top = self.open_translator()
        self.assertIsInstance(top, tk.Toplevel)
        self.hub._open_translator()  # 已經開著：不重複開
        self.assertIs(self.hub.translator, top)
        reloads = []
        self.hub._reload = lambda: reloads.append(1)
        self.hub.translator_app._on_close()
        self.root.update()
        self.assertFalse(top.winfo_exists())
        self.assertEqual(reloads, [1])

    def test_closing_hub_closes_translator_first(self):
        self.open_translator()
        reloads = []
        self.hub._reload = lambda: reloads.append(1)
        self.hub.close()
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()
        self.assertEqual(reloads, [])  # 關翻譯中心時不用重新載入

    def test_service_picker_saves_choice_and_reloads(self):
        import service_picker
        from translator import PROVIDERS
        self.assertTrue(all(p.steps for p in PROVIDERS if p.fields & {"key", "url"}))  # 要填東西的都有步驟
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "provider": "google", "game_dirs": [self.d]}, f)
        reloads = []
        self.hub._reload = lambda: reloads.append(1)
        self.hub._open_picker()
        picker = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)][-1]
        self.assertEqual(picker.title(), "選擇翻譯服務")
        sp = service_picker.ServicePicker(self.root, self.settings_path, on_saved=lambda p: reloads.append(p.id))
        sp.tree.selection_set("deepl")
        sp._on_select()
        self.assertIn(":fx", "".join(sp.provider.steps))
        sp.key_var.set("k:fx")
        sp.tree.selection_set("lmstudio")
        sp._on_select()
        self.assertEqual(sp.url_var.get(), "http://localhost:1234/v1")
        sp._save()
        with open(self.settings_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["provider"], "lmstudio")
        self.assertEqual(saved["per_provider"]["deepl"]["api_key"], "k:fx")  # 填過的金鑰也留著
        self.assertEqual(saved["game_dirs"], [self.d])                   # 其他設定不動
        self.assertEqual(reloads, ["lmstudio"])
        picker.destroy()
        del sp

    def test_log_is_bounded(self):
        for i in range(hub.LOG_LINES + 50):
            self.hub._log(f"line {i}")
        lines = int(self.hub.log_text.index("end-1c").split(".")[0])
        self.assertLessEqual(lines, hub.LOG_LINES + 1)


if __name__ == "__main__":
    unittest.main()
