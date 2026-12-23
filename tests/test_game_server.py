import logging
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

import json
import os
import tempfile
from unittest import mock

import game_server
from game_server import TranslationService, make_server, translate_with_fallback
from settings import _sanitize
from translator.engines import MTEngine
from translator.errors import FatalError
from translator.pipeline import Job, JobConfig

logging.disable(logging.CRITICAL)


class FakeMT(MTEngine):
    def __init__(self, delay=0.0):
        self.delay, self.calls = delay, []

    def translate(self, text):
        self.calls.append(text)
        if self.delay:
            time.sleep(self.delay)
        if "壊" in text:
            raise FatalError("額度用完")
        return text.replace("はい", "是").replace("アリス", "愛麗絲")


class ServiceTest(unittest.TestCase):
    def service(self, **kw):
        s = TranslationService(Job(self.eng, JobConfig(retries=0)))
        self.addCleanup(s.close)
        return s

    def setUp(self):
        self.eng = FakeMT()

    def test_cache_and_stats(self):
        s = self.service()
        self.assertEqual(s.translate("はい"), "是")
        self.assertEqual(s.translate("はい"), "是")
        self.assertEqual(len(self.eng.calls), 1)
        self.assertEqual((s.stats.translated, s.stats.cached), (1, 1))

    def test_failure_returns_none_and_is_not_cached(self):
        s = self.service()
        self.assertIsNone(s.translate("壊れた"))
        self.assertIsNone(s.translate("壊れた"))
        self.assertEqual(s.stats.failed, 2)

    def test_wait_timeout_keeps_translating_in_background(self):
        self.eng.delay = 0.3
        s = self.service()
        with self.assertRaises(TimeoutError):
            s.translate("はい", wait=0.05)
        time.sleep(0.5)
        self.assertEqual(s.translate("はい", wait=0.05), "是")
        self.assertEqual(len(self.eng.calls), 1)

    def test_same_text_in_parallel_is_sent_once(self):
        self.eng.delay = 0.2
        s = self.service()
        out = []
        ts = [threading.Thread(target=lambda: out.append(s.translate("アリス"))) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, ["愛麗絲"] * 5)
        self.assertEqual(len(self.eng.calls), 1)

    def test_set_job_clears_cache(self):
        s = self.service()
        s.translate("はい")
        other = FakeMT()
        s.set_job(Job(other, JobConfig(retries=0)), "other")
        s.translate("はい")
        self.assertEqual(len(other.calls), 1)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.eng = FakeMT()
        self.service = TranslationService(Job(self.eng, JobConfig(retries=0)))
        self.srv = make_server(self.service, port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.service.close)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def get(self, text, **extra):
        q = urllib.parse.urlencode({"from": "ja", "to": "zh-TW", "text": text, **extra})
        with urllib.request.urlopen(f"http://127.0.0.1:{self.srv.server_port}/translate?{q}") as r:
            return r.status, r.read().decode("utf-8"), r.headers.get("Access-Control-Allow-Origin")

    def code(self, text, **extra):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get(text, **extra)
        return cm.exception.code

    def test_xunity_custom_translate_protocol(self):
        self.assertEqual(self.get("はい、\\C[2]アリス\\C[0]"), (200, "是、\\C[2]愛麗絲\\C[0]", "*"))

    def test_failure_returns_502_so_game_uses_fallback(self):
        self.assertEqual(self.code("壊れた"), 502)

    def test_wait_returns_504_when_slow(self):
        self.eng.delay = 1.0
        self.assertEqual(self.code("はい", wait="0.5"), 504)

    def test_bad_requests(self):
        self.assertEqual(self.code(""), 404)
        self.assertEqual(self.code("あ" * 6000), 413)
        self.assertEqual(self.get("はい", wait="abc")[0], 200)  # 壞掉的 wait 當作不限時


class FallbackTest(unittest.TestCase):
    """整批翻譯接力：額度用完換下一個；沒翻成的行交給下一個重翻；已翻好的不重翻。"""

    def run_chain(self, *engines):
        out = os.path.join(tempfile.mkdtemp(), "t.json")
        steps = [(f"服務{i}", lambda e=e: Job(e, JobConfig(retries=0))) for i, e in enumerate(engines)]
        logs = []
        with mock.patch.object(game_server, "chain_steps", return_value=steps):
            r = translate_with_fallback(_sanitize({}), ["はい", "壊アリス", "アリス"], out, logs.append)
        with open(out, encoding="utf-8") as f:
            return r, json.load(f), logs

    def test_quota_switches_to_next_and_failed_lines_are_retried(self):
        class Quota(MTEngine):
            def translate(self, text):
                from translator.errors import RateLimitError
                raise RateLimitError("額度用完")

        class Fixer(FakeMT):
            def translate(self, text):
                self.calls.append(text)
                return text.replace("壊", "").replace("アリス", "愛麗絲")
        class OneBadLine(FakeMT):
            def translate(self, text):
                if "壊" in text:
                    from translator.errors import RequestError
                    raise RequestError("這句被拒絕")
                return super().translate(text)
        second, third = OneBadLine(), Fixer()
        r, out, logs = self.run_chain(Quota(), second, third)
        self.assertEqual(out, {"はい": "是", "壊アリス": "愛麗絲", "アリス": "愛麗絲"})
        self.assertEqual(r["failed"], 0)
        self.assertEqual(third.calls, ["壊アリス"])  # 第三個只補翻第二個沒翻成的那行
        self.assertTrue(any("換下一個" in m for m in logs))

    def test_broken_local_model_is_restarted_once(self):
        import local_model
        name = next(iter(local_model.MODEL_BY_ID.values())).name
        made = []

        class Lost(FakeMT):
            def translate(self, text):
                raise FatalError("HTTP 500 ErrorDeviceLost")

        def make():
            made.append(1)
            return Job(Lost() if len(made) == 1 else FakeMT(), JobConfig(retries=0))
        out = os.path.join(tempfile.mkdtemp(), "t.json")
        with mock.patch.object(game_server, "chain_steps", return_value=[(name, make)]), \
                mock.patch.object(game_server, "stop_local") as stop:
            r = translate_with_fallback(_sanitize({}), ["はい"], out, lambda m: None)
        self.assertEqual((r["failed"], len(made)), (0, 2))   # 重開後同一款接著翻完
        self.assertGreaterEqual(stop.call_count, 1)

    def test_chain_order_uses_keys_and_local_model_last(self):
        s = _sanitize({"provider": "mymemory", "local_model": "hy-mt2-1.8b",
                       "per_provider": {"deepl": {"api_key": "k:fx"}}})
        names = [n for n, _ in game_server.chain_steps(s)]
        self.assertEqual(names[:3], ["MyMemory", "DeepL", "Google 翻譯（非官方）"])
        self.assertIn("混元", names[-1])
        s["auto_chain"] = False
        self.assertEqual([n for n, _ in game_server.chain_steps(s)], ["MyMemory"])
        s["local_only"] = True
        self.assertEqual([n for n, _ in game_server.chain_steps(s)], names[-1:])
        s["local_model"] = ""
        self.assertEqual(game_server.chain_steps(s), [])    # 沒選模型也不會退回線上服務


if __name__ == "__main__":
    unittest.main()
