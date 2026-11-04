"""Server-side GitHub App authentication and revision-checked catalog publishing."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import re
import time
from urllib.parse import quote

import requests

from utils.config_loader import validate_catalog_entry
from utils.r_dictionaries import R_DICTIONARY_PATH, build_als_r_dictionaries_text, catalog_json_text, git_blob_sha


class CatalogError(Exception):
    """An actionable message safe to display without exposing response bodies or keys."""


class CatalogConflict(CatalogError):
    """The editor's starting revision no longer matches GitHub."""


@dataclass(frozen=True)
class GitHubSettings:
    owner: str
    repository: str
    branch: str
    client_id: str
    private_key: str = field(repr=False)
    path: str = "config/config.json"

    @classmethod
    def from_secrets(cls, secrets: Mapping) -> GitHubSettings | None:
        section = secrets.get("github_catalog", {})
        if not isinstance(section, Mapping):
            raise CatalogError("The github_catalog secrets section must be a TOML table.")
        enabled = section.get("enabled", False)
        if not isinstance(enabled, bool):
            raise CatalogError("github_catalog.enabled must be true or false, without quotes.")
        if not enabled:
            return None
        required = ("owner", "repository", "branch", "client_id", "private_key")
        if any(not isinstance(section.get(key), str) or not section[key].strip() for key in required):
            raise CatalogError("GitHub publishing is enabled but required settings are missing. Check the setup guide.")
        values = {key: section[key].strip() for key in required}
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", values[key]) for key in ("owner", "repository")):
            raise CatalogError("Invalid GitHub repository owner or name.")
        # The publishing destination is fixed in code, never supplied by browser inputs.
        return cls(**values)


@dataclass
class CatalogRevision:
    config: dict
    sha: str
    commit_url: str = ""


def validate_catalog(config: object) -> list[str]:
    """Validate the schema consumed by the builder, including parent references."""
    if not isinstance(config, dict):
        return ["The catalog must be a JSON object."]
    errors: list[str] = []
    sections = ("locations", "treatments", "event_types", "sample_methods", "duplicates", "analytes")
    for name in sections:
        section = config.get(name)
        if not isinstance(section, dict) or not section:
            errors.append(f"{name} must be a nonempty object.")
            continue
        for key, entry in section.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                errors.append(f"Invalid entry in {name}.")
                continue
            for attribute in ("id", "label"):
                if not isinstance(entry.get(attribute), str):
                    errors.append(f"{name}.{key}.{attribute} must be text.")
            if isinstance(entry.get("label"), str) and not entry["label"].strip():
                errors.append(f"{name}.{key}.label cannot be blank.")
            for attribute in ("parent_location", "r_label", "treatment_group"):
                if attribute in entry and not isinstance(entry[attribute], str):
                    errors.append(f"{name}.{key}.{attribute} must be text.")
            for flag in ("active", "allow_blank_treatment", "exclude_from_als", "include_in_blank"):
                if flag in entry and not isinstance(entry[flag], bool):
                    errors.append(f"{name}.{key}.{flag} must be true or false.")
            for attribute in ("aliases", "legacy_aliases", "legacy_labels"):
                if attribute in entry and not (
                    isinstance(entry[attribute], list) and all(isinstance(value, str) for value in entry[attribute])
                ):
                    errors.append(f"{name}.{key}.{attribute} must be a list of text values.")
            if name == "analytes":
                for attribute in ("analysis", "analyses_code", "preserved"):
                    if attribute not in entry:
                        errors.append(f"analytes.{key}.{attribute} is required.")
                for attribute in ("analysis", "analyses_code", "preserved", "comment", "label_suffix"):
                    if not isinstance(entry.get(attribute, ""), str):
                        errors.append(f"analytes.{key}.{attribute} must be text.")
                volume = entry.get("volume_ml")
                if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume <= 0:
                    errors.append(f"analytes.{key}.volume_ml must be positive.")
    for name in ("event_numbers", "default_analytes"):
        if not isinstance(config.get(name), list) or not config[name] or not all(isinstance(x, str) for x in config[name]):
            errors.append(f"{name} must be a nonempty list of text values.")
    if errors:
        return errors
    for name in ("locations", "treatments"):
        if not any(entry.get("active", True) for entry in config[name].values()):
            errors.append(f"At least one active {name} entry is required.")
    for name in ("treatments", "event_types", "duplicates"):
        blank = config[name].get("blank", {})
        if blank.get("id") != "" or blank.get("active", True) is not True:
            errors.append(f"{name} must retain its active blank entry with an empty ID.")
    for key, entry in config["treatments"].items():
        if key == "blank":
            continue
        parent = entry.get("parent_location", "")
        if not isinstance(parent, str) or (parent and parent not in config["locations"]):
            errors.append(f"Treatment {key} has an invalid parent location.")
        elif entry.get("active", True) and (not parent or not config["locations"][parent].get("active", True)):
            errors.append(f"Active treatment {key} requires an active parent location.")
    if any(key not in config["analytes"] for key in config["default_analytes"]):
        errors.append("Default analytes must exist in the analyte catalog.")
    return errors


def validate_publication(candidate: dict, base: dict) -> list[str]:
    errors = validate_catalog(candidate)
    if errors:
        return errors
    # The current editor manages only these two sections. Preserve all other definitions.
    editable = {"locations", "treatments"}
    for name in (set(base) | set(candidate)) - editable:
        if candidate.get(name) != base.get(name):
            errors.append(f"The Label Editor cannot publish changes to {name}.")
    for name in editable:
        if set(base[name]) - set(candidate[name]):
            errors.append(f"Retire {name} by marking them inactive instead of deleting them.")
        for key, entry in candidate[name].items():
            if entry == base[name].get(key) or (name == "treatments" and key == "blank"):
                continue
            def entry_errors(catalog: dict, item: dict) -> set[str]:
                return set(validate_catalog_entry(
                    catalog, section_name=name, entry_id=item["id"], label=item["label"],
                    existing_key=key, parent_location=item.get("parent_location", ""),
                    aliases=item.get("aliases", []), legacy_aliases=item.get("legacy_aliases", []),
                    r_label=item.get("r_label", ""), treatment_group=item.get("treatment_group", ""),
                    active=item.get("active", True),
                ))
            previous_errors = entry_errors(base, base[name][key]) if key in base[name] else set()
            errors.extend(f"{name}.{key}: {error}" for error in sorted(entry_errors(candidate, entry) - previous_errors))
    return errors


class GitHubCatalog:
    def __init__(self, settings: GitHubSettings, session=None):
        self.settings = settings
        self._session = session or requests.Session()
        self._token = ""
        self._expires = 0.0

    def _request(self, method: str, path: str, token: str, **kwargs) -> dict:
        try:
            response = self._session.request(
                method, "https://api.github.com" + path,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2026-03-10"},
                timeout=(5, 20), allow_redirects=False, **kwargs,
            )
        except requests.RequestException:
            raise CatalogError("The GitHub request did not complete. Your draft is retained. If publishing, check GitHub history before retrying; the commit may have succeeded.") from None
        if response.status_code == 409:
            raise CatalogConflict("The catalog changed on GitHub. Download your draft, load the latest published catalog, and reapply your edits.")
        if response.status_code not in (200, 201):
            messages = {
                401: "GitHub authentication failed. Ask a maintainer to check the App credentials.",
                403: "GitHub denied this request. Check App permissions, branch rules, and API limits.",
                404: "GitHub could not find the repository, branch, catalog, or App installation. Check the setup.",
                422: "GitHub rejected the update. Check branch protection and repository rules; your draft is retained.",
            }
            raise CatalogError(messages.get(response.status_code, "GitHub returned an unexpected response. Your draft is retained."))
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError
            return body
        except (ValueError, TypeError):
            raise CatalogError("GitHub returned an unreadable response. Your draft is retained.") from None

    def _installation_token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        try:
            import jwt
        except ImportError:
            raise CatalogError("GitHub App signing requires the project requirements to be installed.") from None
        try:
            now = int(time.time())
            signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.settings.client_id},
                                self.settings.private_key, algorithm="RS256")
        except (jwt.exceptions.PyJWTError, ValueError, TypeError):
            raise CatalogError("GitHub App signing failed. Check the PEM private key and install the project requirements.") from None
        owner = quote(self.settings.owner, safe="")
        repo = quote(self.settings.repository, safe="")
        installation = self._request("GET", f"/repos/{owner}/{repo}/installation", signed)
        installation_id = installation.get("id")
        if not isinstance(installation_id, int):
            raise CatalogError("GitHub did not return a valid App installation.")
        result = self._request("POST", f"/app/installations/{installation_id}/access_tokens", signed,
                               json={"repositories": [self.settings.repository], "permissions": {"contents": "write"}})
        try:
            token = result["token"]
            expires = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00")).timestamp()
            if not isinstance(token, str) or not token:
                raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError):
            raise CatalogError("GitHub did not return a usable installation token.") from None
        self._token, self._expires = token, expires
        return token

    def _contents_path(self) -> str:
        s = self.settings
        return f"/repos/{quote(s.owner, safe='')}/{quote(s.repository, safe='')}/contents/{quote(s.path, safe='/')}"

    def load(self) -> CatalogRevision:
        return self._load_at_ref(self.settings.branch)

    def _load_at_ref(self, ref: str) -> CatalogRevision:
        result = self._request("GET", self._contents_path(), self._installation_token(),
                               params={"ref": ref})
        try:
            config = json.loads(base64.b64decode(result["content"]).decode("utf-8"))
            sha = result["sha"]
            if not isinstance(sha, str) or not sha:
                raise ValueError
        except (KeyError, ValueError, TypeError, UnicodeError):
            raise CatalogError("The published catalog could not be decoded.") from None
        if validate_catalog(config):
            raise CatalogError("The published catalog failed validation. Ask a maintainer to inspect config/config.json.")
        return CatalogRevision(config, sha)

    def publish(self, config: dict, base: CatalogRevision, message: str) -> CatalogRevision:
        if not base.sha:
            raise CatalogError("Load the published catalog before making shared edits.")
        errors = validate_publication(config, base.config)
        if errors:
            raise CatalogError("Cannot publish: " + " ".join(errors))
        if not message.strip() or len(message.strip()) > 200:
            raise CatalogError("Enter a change summary of 1 to 200 characters.")
        content = catalog_json_text(config)
        catalog_sha = git_blob_sha(content)
        r_script = build_als_r_dictionaries_text(config, catalog_sha=catalog_sha)
        token = self._installation_token()
        repository = f"/repos/{quote(self.settings.owner, safe='')}/{quote(self.settings.repository, safe='')}"
        branch = quote(self.settings.branch, safe="/")

        # Start from the latest branch tree, preserving unrelated code changes.
        # Read the catalog at that immutable commit and compare it with the
        # editor's original blob SHA before constructing any new Git objects.
        reference = self._request("GET", f"{repository}/git/ref/heads/{branch}", token)
        try:
            parent = reference["object"]["sha"]
            if not isinstance(parent, str) or not parent:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise CatalogError("GitHub did not return the branch revision. Your draft is retained.") from None
        if self._load_at_ref(parent).sha != base.sha:
            raise CatalogConflict("The catalog changed on GitHub. Download your draft, load the latest published catalog, and reapply your edits.")
        commit = self._request("GET", f"{repository}/git/commits/{parent}", token)
        try:
            base_tree = commit["tree"]["sha"]
            if not isinstance(base_tree, str) or not base_tree:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise CatalogError("GitHub did not return a usable repository tree. Your draft is retained.") from None
        tree = self._request("POST", f"{repository}/git/trees", token, json={
            "base_tree": base_tree,
            "tree": [{"path": path, "mode": "100644", "type": "blob", "content": text}
                     for path, text in ((self.settings.path, content), (R_DICTIONARY_PATH, r_script))],
        })
        tree_sha = tree.get("sha")
        if not isinstance(tree_sha, str) or not tree_sha:
            raise CatalogError("GitHub did not confirm the new repository tree. No branch update was requested.")
        new_commit = self._request("POST", f"{repository}/git/commits", token, json={
            "message": "Update AWQP catalog: " + message.strip(), "tree": tree_sha, "parents": [parent],
        })
        commit_sha = new_commit.get("sha")
        if not isinstance(commit_sha, str) or not commit_sha:
            raise CatalogError("GitHub did not confirm the new commit. No branch update was requested.")
        # Only this final, non-forced ref update makes BOTH files visible.
        # A concurrent branch advance rejects the update instead of losing work.
        result = self._request("PATCH", f"{repository}/git/refs/heads/{branch}", token,
                               json={"sha": commit_sha, "force": False})
        if result.get("object", {}).get("sha") != commit_sha:
            raise CatalogError("GitHub may have published the files, but confirmation was incomplete. Check repository history before retrying.")
        url = f"https://github.com/{self.settings.owner}/{self.settings.repository}/commit/{commit_sha}"
        return CatalogRevision(json.loads(content), catalog_sha, url)
