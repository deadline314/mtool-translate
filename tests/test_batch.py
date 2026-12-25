import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import batch_translate
from games import rpgmaker
from tests.test_games import PLUGINS_JS, touch
from translator.pipeline import Progress


class BatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        for name in ("A", "B"):     # 解壓後多包一層
            web = os.path.join(self.d, name, "inner", "www")
            touch(os.path.join(web, "js", "rmmv_core.js"), b"")
            touch(os.path.join(web, "js", "rpg_core.js"), b"")
            touch(os.path.join(web, "js", "plugins.js"), PLUGINS_JS.encode())
            touch(os.path.join(web, "index.html"), b"")
            touch(os.path.join(self.d, name, "inner", "Game.exe"), b"MZ")

    def test_one_failure_does_not_stop_the_rest(self):
        found = list(batch_translate.find_all([self.d]))
        self.assertEqual([os.path.basename(os.path.dirname(g.root)) for g in found], ["A", "B"])
        done = []

        def install(adapter, game, log=print, translate=None):
            if translate and game is found[0]:
                raise RuntimeError("壞掉")
            done.append((game.root, bool(translate)))
            return "完成"
        out = io.StringIO()
        with mock.patch.object(rpgmaker.RPGMakerAdapter, "install", install), \
                mock.patch.object(batch_translate, "running", lambda g: False), contextlib.redirect_stdout(out):
            bad = batch_translate.run(found, "")
        self.assertEqual(bad, 1)
        self.assertEqual(done, [(found[0].root, False), (found[1].root, False), (found[1].root, True)])  # 先裝、再翻
        self.assertIn("程式錯誤：RuntimeError", out.getvalue())

    def test_progress_is_printed_but_game_text_is_not(self):
        job, out = mock.Mock(), io.StringIO()
        with contextlib.redirect_stdout(out):
            batch_translate.show_progress(job)
            for done in (1, 2, 200):        # 第 2 次太快，不印；全部完成一定印
                job.on_progress(Progress("翻譯", done, 200, eta=120.0))
            batch_translate.say("共 200 行文字")
            batch_translate.say("翻譯失敗，保留原文：こんにちは")
        self.assertEqual(len(out.getvalue().splitlines()), 3)
        self.assertIn("1 / 200 行（0%），約剩 2 分鐘", out.getvalue())
        self.assertNotIn("こんにちは", out.getvalue())


if __name__ == "__main__":
    unittest.main()
