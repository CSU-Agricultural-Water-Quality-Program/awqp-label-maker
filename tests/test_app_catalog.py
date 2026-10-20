"""Exercise real Streamlit reruns with GitHub replaced by a controlled service."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from utils.github_catalog import CatalogConflict, CatalogError, CatalogRevision


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "config/config.json"


class AppCatalogTests(unittest.TestCase):
    def setUp(self):
        self.original_bytes = CATALOG_PATH.read_bytes()
        self.catalog = json.loads(self.original_bytes)
        self.load_patch = patch("utils.github_catalog.GitHubCatalog.load", return_value=CatalogRevision(deepcopy(self.catalog), "original-sha"))
        self.publish_patch = patch("utils.github_catalog.GitHubCatalog.publish")
        self.network_patch = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected live API request"))
        self.load = self.load_patch.start()
        self.publish = self.publish_patch.start()
        self.network_patch.start()
        self.addCleanup(self.load_patch.stop)
        self.addCleanup(self.publish_patch.stop)
        self.addCleanup(self.network_patch.stop)

    def tearDown(self):
        self.assertEqual(CATALOG_PATH.read_bytes(), self.original_bytes, "Shared GUI actions changed the local catalog")

    def app(self, shared=True, unlocked=False):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=15)
        app.secrets["admin_password"] = "synthetic-password"
        if shared:
            app.secrets["github_catalog"] = {
                "enabled": True, "owner": "AWQP", "repository": "labels", "branch": "main",
                "client_id": "synthetic-client-id", "private_key": "SYNTHETIC-SECRET-NEVER-SHOW",
            }
        if unlocked:
            app.session_state["admin_authenticated"] = True
            app.session_state["page"] = "Label Editor"
        app.run()
        self.assertFalse(app.exception)
        return app

    def draft(self, app):
        changed = deepcopy(self.catalog)
        changed["locations"]["NEW"] = {"id": "NEW", "label": "New test location"}
        app.session_state["catalog_draft"] = changed
        app.run()
        self.assertFalse(app.exception)
        return changed

    def test_unconfigured_app_and_editor_remain_available(self):
        app = self.app(shared=False, unlocked=True)
        self.assertFalse(self.load.called)
        self.assertTrue(any("not configured" in x.value for x in app.info))
        self.assertFalse(self.publish.called)

    def test_shared_catalog_is_pinned_until_explicit_refresh(self):
        app = self.app()
        self.assertEqual(self.load.call_count, 1)
        updated = deepcopy(self.catalog)
        updated["locations"]["K"]["label"] = "Published change"
        self.load.return_value = CatalogRevision(updated, "next-sha")
        app.run()
        self.assertEqual(self.load.call_count, 1)
        self.assertEqual(app.session_state["catalog_revision"].sha, "original-sha")
        app.button("load_latest_catalog").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["catalog_revision"].sha, "next-sha")
        fresh = self.app()
        self.assertEqual(fresh.session_state["catalog_revision"].sha, "next-sha")

    def test_save_new_location_creates_private_draft_without_writing_file(self):
        app = self.app(unlocked=True)
        next(x for x in app.text_input if x.label.startswith("Location ID code")).set_value("NEW")
        next(x for x in app.text_input if x.label.startswith("Location label")).set_value("New test location")
        next(x for x in app.checkbox if x.label == "Site has no treatments").check()
        next(x for x in app.button if x.label == "Save location").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any(x["id"] == "NEW" for x in app.session_state["catalog_draft"]["locations"].values()))
        self.assertNotIn("NEW", app.session_state["catalog_revision"].config["locations"])
        self.assertFalse(self.publish.called)

    def test_successful_publication_updates_session_and_clears_draft(self):
        app = self.app(unlocked=True)
        draft = self.draft(app)
        self.assertTrue(app.button("publish_catalog").disabled)
        app.text_input("catalog_change_summary").set_value("Add test location").run()
        self.publish.return_value = CatalogRevision(deepcopy(draft), "new-sha")
        app.button("publish_catalog").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.publish.call_count, 1)
        args = self.publish.call_args.args
        self.assertEqual(args[1].sha, "original-sha")
        self.assertEqual(args[2], "Add test location")
        self.assertNotIn("catalog_draft", app.session_state)
        self.assertEqual(app.session_state["catalog_revision"].sha, "new-sha")

    def test_conflicting_publication_retains_draft(self):
        app = self.app(unlocked=True)
        draft = self.draft(app)
        app.text_input("catalog_change_summary").set_value("Add test location").run()
        self.publish.side_effect = CatalogConflict("Catalog changed; reload before publishing")
        app.button("publish_catalog").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["catalog_draft"], draft)
        self.assertEqual(app.session_state["catalog_revision"].sha, "original-sha")
        self.assertTrue(any("Catalog changed" in x.value for x in app.error))

    def test_uploaded_catalog_cannot_publish_and_locked_editor_cannot_publish(self):
        app = self.app(unlocked=True)
        self.draft(app)
        app.session_state["custom_config"] = deepcopy(self.catalog)
        app.session_state["custom_config_source"] = "Uploaded test config"
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(any(x.key == "publish_catalog" for x in app.button))
        app.session_state["admin_authenticated"] = False
        app.run()
        self.assertFalse(any(x.key == "publish_catalog" for x in app.button))
        self.assertFalse(self.publish.called)

    def test_batches_block_editing_and_require_consent_before_refresh(self):
        app = self.app(unlocked=True)
        batch = {"groups": [{"location_key": "K", "event_number": "01"}]}
        app.session_state["sample_plan"] = deepcopy(batch)
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(any(x.key == "save_locations_table" for x in app.button))
        self.assertTrue(app.button("load_latest_catalog").disabled)
        self.assertEqual(app.session_state["sample_plan"], batch)
        app.checkbox("discard_catalog_work").check().run()
        self.load.side_effect = CatalogError("GitHub unavailable")
        app.button("load_latest_catalog").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["sample_plan"], batch)
        self.assertEqual(app.session_state["catalog_revision"].sha, "original-sha")
        self.load.side_effect = None
        app.button("load_latest_catalog").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["sample_plan"]["groups"], [])

    def test_initial_connection_failure_does_not_use_bundled_catalog(self):
        self.load.side_effect = CatalogError("Shared catalog unavailable")
        app = self.app()
        self.assertNotIn("catalog_revision", app.session_state)
        self.assertFalse(any(x.label == "Pages" for x in app.radio))
        self.assertTrue(any("Shared catalog unavailable" in x.value for x in app.error))


if __name__ == "__main__":
    unittest.main()
