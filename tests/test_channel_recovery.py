"""Offline regression tests; never connects to Telegram or sends a message."""
import asyncio
import unittest
from pathlib import Path
import yaml

from jobbot.db import DB
from jobbot.filters import VacancyFilter, extract_contacts
from jobbot.webreader import WebReader, ChannelTemporaryError, ChannelUnavailable, parse_page


class ChannelRecoveryTests(unittest.TestCase):
    def test_only_verified_auto_disabled_recovered_once(self):
        db = DB(":memory:")
        sources = {"design": ["retrylive", "removeme", "manualold", "fail404", "unverified", "oldremoved"]}
        db.sync_channels(sources)
        db.set_last_id("retrylive", 999)
        for name in ("retrylive", "manualold", "unverified"):
            db.set_channel_error(name, "недоступен: HTTP 429", disable=True)
        db.set_channel_error("fail404", "недоступен: HTTP 404", disable=True)
        db.add_channel("manualold", "design")
        db.disable_channel("manualold")
        db.disable_channel("removeme")
        # old removal may have manual=0, but had no automatic error
        db.conn.execute("UPDATE channels SET enabled=0 WHERE username='oldremoved'")
        db.sync_channels(sources, ["retrylive", "manualold", "removeme", "fail404", "oldremoved"])
        active = {r["username"]: r for r in db.active_channels()}
        self.assertEqual(set(active), {"retrylive", "fail404"})
        self.assertEqual(active["retrylive"]["last_id"], 0)
        db.set_channel_error("fail404", "недоступен: HTTP 404", disable=True)
        db.sync_channels(sources, ["retrylive", "fail404"])
        self.assertEqual({r["username"] for r in db.active_channels()}, {"retrylive"})
        db.conn.close()


class FilterTests(unittest.TestCase):
    def test_target_role_and_incidental_keywords(self):
        cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text())
        f = VacancyFilter(cfg["keywords"])
        self.assertGreaterEqual(f.check("Веб-дизайнер\nОпыт Figma, для сайта Ozon. Плюсом motion. Пишите @personTest").score, 3)
        self.assertFalse(f.check("Motion designer\nНужно 3D моделирование, Figma пригодится. Пишите @personTest").ok)
        self.assertFalse(f.check("Ищу работу UI/UX дизайнер\nПишите @personTest; опыт Figma 5 лет").ok)

    def test_explicit_contact_only(self):
        def contact(text, **kw):
            return extract_contacts(text, **kw).primary_tg
        self.assertEqual(contact("Вакансия\nПишите @personTest\nАдмин канала @adminSome"), "personTest")
        self.assertIsNone(contact("Вакансия\nОтклик: https://t.me/personTest/123"))
        self.assertIsNone(contact("Вакансия\nРазместить вакансию: @adminSome"))
        self.assertIsNone(contact("Вакансия\nКонтакт: @knownchannel", excluded_usernames=["knownchannel"]))
        self.assertEqual(contact("Вакансия\nОткликнуться", entity_urls=["Откликнуться: https://t.me/personTest"]), "personTest")
        self.assertIsNone(contact("Вакансия\nКонтакты:\n@personTest\nОтклик: @personTwo"))
        self.assertIsNone(contact("Контакт: mail@mycompany.com"))
        self.assertIsNone(contact("Вакансия @randomperson"))


class WebReaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_errors(self):
        class Response:
            def __init__(self, status): self.status = status
            async def __aenter__(self): return self
            async def __aexit__(self, *exc): pass
            async def text(self): return "ok"

        class Session:
            def __init__(self, status): self.status = status
            def get(self, *args, **kwargs): return Response(self.status)

        reader = WebReader()
        for status in (403, 429, 500, 503):
            reader.session = Session(status)
            with self.assertRaises(ChannelTemporaryError):
                await reader._get("fixture")
        for status in (404, 410):
            reader.session = Session(status)
            with self.assertRaises(ChannelUnavailable):
                await reader._get("fixture")
        reader.session = Session(200)
        self.assertEqual(await reader._get("fixture"), "ok")

    def test_hidden_contact_label(self):
        html = '<div class="tgme_channel_history"><div class="tgme_widget_message" data-post="fixture/1"><div class="tgme_widget_message_text">Вакансия<br><a href="https://t.me/personTest">Откликнуться</a></div><time datetime="2026-12-29T10:00:00+00:00"></time></div></div>'
        posts, ok = parse_page(html)
        self.assertTrue(ok)
        self.assertEqual(len(posts), 1)
        self.assertEqual(extract_contacts(posts[0].text, entity_urls=posts[0].links).primary_tg, "personTest")


if __name__ == "__main__":
    unittest.main()
