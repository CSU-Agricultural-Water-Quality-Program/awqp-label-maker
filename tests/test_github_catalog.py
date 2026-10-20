from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from utils.github_catalog import (
    CatalogConflict, CatalogError, CatalogRevision, GitHubCatalog, GitHubSettings,
    validate_catalog, validate_publication,
)


ROOT = Path(__file__).resolve().parents[1]


class Response:
    def __init__(self, body=None, status=200):
        self.status_code = status
        self.body = body

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class GitHubCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem = cls.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()).decode()
        cls.settings = GitHubSettings("AWQP", "labels", "main", "client-id", cls.pem)
        cls.catalog = json.loads((ROOT / "config/config.json").read_text(encoding="utf-8"))

    def auth_responses(self):
        expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        return [Response({"id": 42}), Response({"token": "synthetic-installation-token", "expires_at": expiry}, 201)]

    def contents_response(self, config=None, sha="starting-sha"):
        data = json.dumps(config or self.catalog).encode()
        return Response({"sha": sha, "content": base64.b64encode(data).decode()})

    def test_disabled_and_incomplete_settings(self):
        self.assertIsNone(GitHubSettings.from_secrets({}))
        self.assertIsNone(GitHubSettings.from_secrets({"github_catalog": {"enabled": False}}))
        for settings in ({"enabled": True}, {"enabled": "false"}):
            with self.assertRaises(CatalogError):
                GitHubSettings.from_secrets({"github_catalog": settings})
        self.assertNotIn(self.pem, repr(self.settings))

    def test_current_catalog_is_valid_and_new_conflicts_are_blocked(self):
        self.assertEqual(validate_catalog(self.catalog), [])
        changed = deepcopy(self.catalog)
        changed["locations"]["NEW"] = {"id": "NEW", "label": "New test site"}
        self.assertEqual(validate_publication(changed, self.catalog), [])
        changed["locations"]["NEW"]["id"] = changed["locations"]["K"]["id"]
        self.assertTrue(validate_publication(changed, self.catalog))

    def test_invalid_schema_and_relationships_are_rejected(self):
        for field, value in (("locations", []), ("default_analytes", ["missing"]), ("event_numbers", "01")):
            changed = deepcopy(self.catalog)
            changed[field] = value
            self.assertTrue(validate_catalog(changed))
        changed = deepcopy(self.catalog)
        changed["treatments"]["NEW"] = {"id": "NEW", "label": "New", "parent_location": "missing"}
        self.assertTrue(validate_catalog(changed))
        changed = deepcopy(self.catalog)
        changed["treatments"]["blank"]["id"] = "CHANGED"
        self.assertTrue(validate_catalog(changed))
        changed = deepcopy(self.catalog)
        del changed["analytes"]["1"]["analysis"]
        self.assertTrue(validate_catalog(changed))
        changed = deepcopy(self.catalog)
        changed["treatments"]["blank"]["r_label"] = 123
        self.assertTrue(validate_catalog(changed))

    def test_deletions_and_uneditable_sections_are_rejected(self):
        changed = deepcopy(self.catalog)
        del changed["locations"]["COW"]
        self.assertTrue(validate_publication(changed, self.catalog))
        changed = deepcopy(self.catalog)
        changed["analytes"]["1"]["volume_ml"] = 999
        self.assertTrue(validate_publication(changed, self.catalog))

    def test_load_publish_and_token_reuse(self):
        session = FakeSession(*self.auth_responses(), self.contents_response(),
                              Response({"content": {"sha": "new-sha"}, "commit": {"html_url": "https://github.com/test/commit/1"}}, 200))
        client = GitHubCatalog(self.settings, session)
        original = client.load()
        draft = deepcopy(original.config)
        draft["locations"]["NEW"] = {"id": "NEW", "label": "New test site"}
        published = client.publish(draft, original, "Add test site")
        self.assertEqual(published.sha, "new-sha")
        self.assertNotIn("NEW", original.config["locations"])
        self.assertEqual(len(session.calls), 4)
        claims = jwt.decode(session.calls[0][2]["headers"]["Authorization"].split()[1],
                            self.key.public_key(), algorithms=["RS256"])
        self.assertEqual(claims["iss"], "client-id")
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)
        self.assertEqual(session.calls[1][2]["json"], {"repositories": ["labels"], "permissions": {"contents": "write"}})
        self.assertEqual(session.calls[2][2]["params"], {"ref": "main"})
        method, url, options = session.calls[-1]
        self.assertEqual(method, "PUT")
        self.assertTrue(url.endswith("/contents/config/config.json"))
        self.assertEqual(options["json"]["sha"], "starting-sha")
        self.assertEqual(options["json"]["branch"], "main")
        self.assertEqual(json.loads(base64.b64decode(options["json"]["content"])), draft)
        self.assertFalse(options["allow_redirects"])
        self.assertEqual(options["timeout"], (5, 20))

    def test_expired_token_is_replaced(self):
        session = FakeSession(*self.auth_responses(), self.contents_response(),
                              *self.auth_responses(), self.contents_response())
        client = GitHubCatalog(self.settings, session)
        client.load()
        client._expires = 0
        client.load()
        self.assertEqual(len(session.calls), 6)

    def test_stale_publication_retains_draft_and_starting_sha(self):
        session = FakeSession(*self.auth_responses(), Response({"message": "sensitive body"}, 409))
        client = GitHubCatalog(self.settings, session)
        draft = deepcopy(self.catalog)
        draft["locations"]["NEW"] = {"id": "NEW", "label": "New site"}
        before = deepcopy(draft)
        with self.assertRaises(CatalogConflict):
            client.publish(draft, CatalogRevision(self.catalog, "old-sha"), "Add site")
        self.assertEqual(draft, before)
        self.assertEqual(session.calls[-1][2]["json"]["sha"], "old-sha")

    def test_api_errors_and_network_failures_are_sanitized(self):
        for status in (401, 403, 404, 422, 500, 302):
            client = GitHubCatalog(self.settings, FakeSession(Response({"message": self.pem}, status)))
            with self.assertRaises(CatalogError) as raised:
                client.load()
            self.assertNotIn("PRIVATE KEY", str(raised.exception))
        client = GitHubCatalog(self.settings, FakeSession(requests.ConnectionError("sensitive token")))
        with self.assertRaises(CatalogError) as raised:
            client.load()
        self.assertNotIn("sensitive token", str(raised.exception))

    def test_bad_key_and_malformed_remote_catalog_are_sanitized(self):
        bad = GitHubSettings("AWQP", "labels", "main", "client", "PRIVATE-KEY-SENTINEL")
        with self.assertRaises(CatalogError) as raised:
            GitHubCatalog(bad, FakeSession()).load()
        self.assertNotIn("SENTINEL", str(raised.exception))
        client = GitHubCatalog(self.settings, FakeSession(*self.auth_responses(), self.contents_response({"locations": {}})))
        with self.assertRaises(CatalogError):
            client.load()

    def test_invalid_publication_does_not_make_network_requests(self):
        session = FakeSession()
        client = GitHubCatalog(self.settings, session)
        base = CatalogRevision(self.catalog, "sha")
        with self.assertRaises(CatalogError):
            client.publish(self.catalog, base, "")
        changed = deepcopy(self.catalog)
        changed["locations"] = []
        with self.assertRaises(CatalogError):
            client.publish(changed, base, "Invalid")
        self.assertFalse(session.calls)


if __name__ == "__main__":
    unittest.main()
