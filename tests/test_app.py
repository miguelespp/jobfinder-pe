"""Interface tests. Apify is always mocked and the database is temporary."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")
ITEMS = [{"title": "Data Engineer", "url": "https://example.com/1", "description": "Docker y buenas prácticas"}]


def reply(data):
    return Mock(json=Mock(return_value=data), raise_for_status=Mock())


class AppTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        # A fake token keeps the real one in .env out of the tests.
        for patcher in (
            patch.dict(os.environ, {"APIFY_TOKEN": "test-token", "APIFY_ACTOR_ID": "test~actor"}),
            patch("requests.post", return_value=reply({"data": {"id": "run1"}})),
            patch("requests.get", side_effect=self.fake_get),
        ):
            mocked = patcher.start()
            self.addCleanup(patcher.stop)
            if getattr(patcher, "attribute", None) == "post":
                self.post = mocked
        self.run_status = "SUCCEEDED"
        self.offline = False

    def fake_get(self, url, **_):
        if self.offline:
            raise requests.ConnectionError("offline")
        if "/datasets/" in url:
            return reply(ITEMS)
        return reply({"data": {"status": self.run_status, "defaultDatasetId": "data1"}})

    def query(self, sql, *args):
        with closing(sqlite3.connect("jobradar.db")) as conn, conn:
            return conn.execute(sql, args).fetchall()

    def open_app(self):
        app = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)

    def labels(self, app):
        return [b.label for b in app.button]

    def test_opening_the_app_never_starts_the_actor(self):
        self.open_app()
        self.post.assert_not_called()

    def test_scraping_summary_survives_the_reload(self):
        app = self.open_app()
        self.click(app, "🚀 Ejecutar scraping")
        self.assertIn("1 nuevas ofertas", app.success[0].value)
        self.assertNotIn("Recuperar resultados", self.labels(app))

    def test_interrupted_run_is_recovered_without_starting_another(self):
        app = self.open_app()
        self.offline = True
        self.click(app, "🚀 Ejecutar scraping")
        self.assertTrue(app.error)
        self.offline = False
        app = self.open_app()  # A new session also remembers the run.
        self.assertTrue(next(b for b in app.button if "Ejecutar" in b.label).disabled)
        self.click(app, "Recuperar resultados")
        self.assertIn("1 nuevas ofertas", app.success[0].value)
        self.assertEqual(self.post.call_count, 1)
        self.assertNotIn("Recuperar resultados", self.labels(app))

    def test_failed_run_does_not_stay_pending(self):
        self.run_status = "FAILED"
        app = self.open_app()
        self.click(app, "🚀 Ejecutar scraping")
        self.assertIn("FAILED", app.error[0].value)
        self.assertNotIn("Recuperar resultados", self.labels(app))

    def test_profile_change_reaches_saved_offers_and_keeps_status(self):
        app = self.open_app()
        self.click(app, "🚀 Ejecutar scraping")
        before = self.query("SELECT match_score FROM jobs")[0][0]
        self.query("UPDATE jobs SET status='Postulé'")
        self.query("INSERT INTO settings VALUES('matching_profile',?)",
                   json.dumps({"technologies": ["Docker"], "roles": ["Data Engineer"]}))
        app = self.open_app()
        score, status = self.query("SELECT match_score, status FROM jobs")[0]
        self.assertGreater(score, before)
        self.assertEqual(status, "Postulé")
        next(s for s in app.selectbox if s.label == "Puesto").select("Data Engineer").run()
        self.assertTrue(any("1 ofertas coinciden" in c.value for c in app.caption))

    def test_old_false_internships_are_repaired(self):
        app = self.open_app()
        self.click(app, "🚀 Ejecutar scraping")
        self.query("UPDATE jobs SET experience_level='Practicante'")
        self.query("DELETE FROM settings WHERE key='repair_false_internships'")
        self.open_app()
        self.assertEqual(self.query("SELECT experience_level FROM jobs"), [("No indicado",)])


if __name__ == "__main__":
    unittest.main()
