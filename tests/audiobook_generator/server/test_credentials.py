"""Credential policy, HTTP boundary, persistence and worker isolation."""

import json
import logging
import os
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from audiobook_generator.core.synthesis_log import progress, with_chapter
from audiobook_generator.server import credentials, providers
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.server.models import TTS
from audiobook_generator.server.security import redact_message

from .helpers import Base, Fake

URL = "/api/settings/credentials"
KEYS = {"azure": "MS_TTS_KEY", "gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY"}
SECRETS = {name: f"opaque-{name}-CANARY" for name in KEYS}


class CredentialProvider(Fake):
    """Exercise both real worker entry points without contacting a provider."""

    def __init__(self, config):
        super().__init__(config)
        if os.getenv("GEMINI_API_KEY") != SECRETS["gemini"]:
            raise AssertionError("Missing worker key")
        if os.getenv("OPENAI_API_KEY"):
            raise AssertionError("Unrelated OpenAI key in Gemini worker")
        (self.root / "planned").touch()

    @with_chapter
    def text_to_speech(self, text, path, tags):
        key = os.environ["GEMINI_API_KEY"]
        logging.getLogger("eta.progress").error("provider failed %s", key)
        logging.getLogger("eta.progress").info("chapter_failed", extra={"idx": key})
        progress.debug("Gemini split chunks=3 max_chars=1000")
        progress.info("Gemini chunk=1/3 chars=120")
        progress.warning("Gemini retry=1/6 wait=1s detail=%s", key)
        progress.warning("Gemini retry=1/6 wait=1s code=no_audio. A repeated request may incur charges.")
        progress.logger.info("untrusted-CANARY %s", text)
        progress.logger.getChild("other").error("child-CANARY", extra={"synthesis_event": True})
        progress.info("destination /private/path-CANARY")
        progress.info("endpoint https://private-CANARY.invalid")
        try:
            raise ValueError("exception-CANARY")
        except ValueError as exc:
            progress.exception("stack-CANARY")
            progress.error("exception=%s", exc)
        if key == SECRETS["gemini"] and key not in redact_message(f"error {key}"):
            (self.root / "converted").touch()
        raise RuntimeError(key)


class PolicyTests(unittest.TestCase):
    def test_environment(self):
        with patch.dict(os.environ, clear=True):
            for raw, expected in [
                ("", None),
                ("1", True),
                ("TrUe", True),
                ("YES", True),
                ("0", False),
                ("FALSE", False),
                ("No", False),
            ]:
                os.environ["ETA_UI_CREDENTIALS"] = raw
                self.assertIs(ServerConfig.from_env().ui_credentials, expected)
            os.environ["ETA_UI_CREDENTIALS"] = "maybe"
            with self.assertRaises(ValueError):
                ServerConfig.from_env()

    def test_auto(self):
        for host in ("127.0.0.1", "LOCALHOST", "::1", "::", "0.0.0.0", "192.168.1.1"):
            config = ServerConfig(host=host, auth_token=None, ui_credentials=None)
            expected = host in ("127.0.0.1", "LOCALHOST", "::1")
            self.assertEqual(config.ui_credentials_policy()[0], expected)
            config.auth_token = "test"
            self.assertEqual(config.ui_credentials_policy(), (True, None))


class CredentialsTests(Base):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        for key in (
            *KEYS.values(),
            "GOOGLE_API_KEY",
            "MS_TTS_REGION",
            "OPENAI_BASE_URL",
            "ETA_AUTH_TOKEN",
            "ETA_UI_CREDENTIALS",
            "ETA_OPENAI_ENDPOINTS",
        ):
            os.environ.pop(key, None)
        super().setUp()
        self.path = self.root / "credentials.json"

    def check(self, response, status=200, error=None):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("CANARY", response.text)
        data = response.json()
        if error:
            self.assertEqual(data["error"]["code"], error)
        return data

    def put(self, provider, values=None):
        if values is None:
            values = {KEYS[provider]: SECRETS[provider]}
        return self.client.put(URL, json=dict(provider=provider, values=values))

    def available(self):
        data = self.check(self.client.get("/api/providers"))
        return {
            p["id"] for p in data["providers"] if p["id"] in KEYS and p["available"]
        }

    def test_write_only_and_live_catalog(self):
        self.assertEqual(self.available(), set())
        initial = self.check(self.client.get(URL))
        self.assertTrue(initial["editable"])
        self.assertEqual(set(initial["providers"]), set(KEYS))
        for name, key in KEYS.items():
            self.assertEqual(initial["providers"][name]["source"], "unset")
            provider = self.check(self.put(name))["providers"][name]
            self.assertEqual(provider["configured"], name != "azure")
            self.assertEqual(
                provider["fields"][key],
                dict(configured=True, source="stored", secret=True, value=None),
            )
            self.assertNotIn(key, os.environ)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.available(), {"gemini", "openai"})
        data = self.check(
            self.put("azure", {"MS_TTS_REGION": " EastUS ", "MS_TTS_KEY": " "})
        )
        self.assertEqual(data, self.check(self.client.get(URL)))
        self.assertEqual(
            data["providers"]["azure"]["fields"]["MS_TTS_REGION"],
            dict(configured=True, secret=False, source="stored", value="eastus"),
        )
        self.assertEqual(self.available(), set(KEYS))
        values = {key: SECRETS[name] for name, key in KEYS.items()}
        values["MS_TTS_REGION"] = "eastus"
        self.assertEqual(
            json.loads(self.path.read_text()), {"version": 1, "values": values}
        )
        remaining = set(KEYS)
        for name in KEYS:
            data = self.check(self.client.delete(f"{URL}/{name}"))
            self.assertEqual(data["providers"][name]["source"], "unset")
            remaining.remove(name)
            self.assertEqual(self.available(), remaining)

    def test_reject_unmanaged_and_invalid_values(self):
        for key in (
            "OPENAI_BASE_URL",
            "HTTP_PROXY",
            "GOOGLE_API_KEY",
            "PIPER_PATH",
            "plugin",
            "MS_TTS_KEY",
            "OPENAI_API_KEY",
        ):
            self.check(self.put("gemini", {key: "CANARY"}), 422, "invalid_request")
        for value in ("a\nb", "a\r", "a\x00", "a\t", "x" * 4097, " ", 123, None):
            self.check(self.put("azure", {"MS_TTS_KEY": value}), 422, "invalid_request")
        for region in ("east us; rm", "-west", "a", "x" * 41, "https://example.org"):
            self.check(
                self.put("azure", {"MS_TTS_KEY": "CANARY", "MS_TTS_REGION": region}),
                422,
                "invalid_region",
            )
        self.check(self.put("azure", {}), 422, "invalid_request")
        self.check(self.put("edge", {"MS_TTS_KEY": "CANARY"}), 422, "invalid_request")
        self.check(self.client.delete(URL + "/edge"), 422, "invalid_request")
        self.assertFalse(self.path.exists())

    def test_env_locks(self):
        for name, key in [*KEYS.items(), ("gemini", "GOOGLE_API_KEY")]:
            with self.subTest(key=key), patch.dict(os.environ, {key: "env-CANARY"}):
                data = self.check(self.client.get(URL))["providers"][name]
                self.assertEqual(data["source"], "env")
                self.assertEqual(data["env_alias_configured"], key == "GOOGLE_API_KEY")
                self.assertTrue(data["fields"][KEYS[name]]["configured"])
                self.assertIsNone(data["fields"][KEYS[name]]["value"])
                self.check(self.put(name), 409, "env_managed")
                self.check(self.client.delete(f"{URL}/{name}"), 409, "env_managed")
                self.assertFalse(self.path.exists())

    def test_child_env_respects_alias_and_nonempty_values(self):
        for name in KEYS:
            self.check(self.put(name))
        with patch.dict(
            os.environ, GOOGLE_API_KEY="google", MS_TTS_KEY="azure", OPENAI_API_KEY=""
        ):
            for name in KEYS:
                credentials.apply_to_child_env(self.root, TTS(id=name))
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            self.assertEqual(os.environ["MS_TTS_KEY"], "azure")
            self.assertEqual(os.environ["OPENAI_API_KEY"], SECRETS["openai"])
            self.assertIsNone(credentials.effective_value(self.config, "PATH"))

    def test_custom_worker_cannot_use_saved_cloud_keys(self):
        for name in KEYS:
            self.check(self.put(name))
        self.config.openai_endpoints["local"] = {
            "url": "http://localhost",
            "key_env": "GEMINI_API_KEY",
        }
        credentials.apply_to_child_env(
            self.root, TTS(id="openai", options={"endpoint_id": "local"})
        )
        self.assertTrue(set(KEYS.values()).isdisjoint(os.environ))
        self.assertIsNone(providers.endpoint(self.config, "local").key)

    def test_mixed_and_shadowed(self):
        self.check(self.put("azure"))
        os.environ["MS_TTS_KEY"] = "env-CANARY"
        self.assertEqual(
            credentials.effective_value(self.config, "MS_TTS_KEY"), "env-CANARY"
        )
        before = self.path.read_bytes()
        self.check(
            self.put("azure", {"MS_TTS_KEY": "x", "MS_TTS_REGION": "eastus"}),
            409,
            "env_managed",
        )
        self.assertEqual(self.path.read_bytes(), before)
        data = self.check(self.put("azure", {"MS_TTS_REGION": "eastus"}))["providers"][
            "azure"
        ]
        self.assertTrue(data["configured"])
        self.assertEqual(data["source"], "mixed")
        data = self.check(self.client.delete(URL + "/azure"))["providers"]["azure"]
        self.assertEqual(data["source"], "env")
        self.assertFalse(data["configured"])
        self.assertEqual(json.loads(self.path.read_text())["values"], {})

    def test_policy(self):
        for host, override, reason in [
            ("0.0.0.0", None, "non_loopback_without_auth"),
            ("127.0.0.1", False, "disabled_by_policy"),
        ]:
            self.config.host, self.config.ui_credentials = host, override
            data = self.check(self.client.get(URL))
            self.assertFalse(data["editable"])
            self.assertEqual(data["readonly_reason"], reason)
            self.check(self.put("azure"), 403, "ui_credentials_disabled")
            self.check(
                self.client.delete(URL + "/azure"), 403, "ui_credentials_disabled"
            )
        self.config.host, self.config.ui_credentials = "0.0.0.0", True
        self.assertTrue(self.check(self.put("azure"))["editable"])

    def test_auth_csrf_and_queries(self):
        self.config.host = "0.0.0.0"
        self.config.auth_token = "test-token"

        def requests():
            return [
                self.client.get(URL),
                self.put("openai"),
                self.client.delete(URL + "/openai"),
            ]

        for response in requests():
            self.check(response, 401, "authentication_required")
        del self.client.headers["X-ETA-CSRF"]
        self.client.headers["Authorization"] = "Bearer test-token"
        for response in requests()[1:]:
            self.check(response, 403, "csrf_failed")
        del self.client.headers["Origin"]
        for response in requests():
            self.assertTrue(self.check(response)["editable"])
        self.check(self.client.get(URL + "?token=x"), 422, "invalid_query")
        self.check(self.client.put(URL + "?x=y", json={}), 422, "invalid_query")
        self.check(
            self.client.delete(URL + "/openai?delete_files=true"), 422, "invalid_query"
        )

    def test_browser_session_and_body_limit(self):
        self.config.auth_token = "login-token"
        self.client.headers["X-ETA-CSRF"] = self.client.get("/api/auth/status").json()[
            "csrf_token"
        ]
        login = self.client.post("/api/auth/login", json={"token": "login-token"})
        self.check(self.put("azure"), 403, "csrf_failed")
        self.client.headers["X-ETA-CSRF"] = self.check(login)["csrf_token"]
        self.check(self.put("azure"))
        self.check(
            self.put("azure", {"MS_TTS_KEY": "x" * 262145}), 413, "body_too_large"
        )
        self.client.headers["Origin"] = "https://untrusted.example"
        self.check(self.client.delete(URL + "/azure"), 403, "csrf_failed")

    def test_symlink_and_bad_storage(self):
        target = self.root / "other"
        target.write_text('{"version":1,"values":{}}')
        self.path.symlink_to(target)
        for response in (
            self.client.get(URL),
            self.put("azure"),
            self.client.delete(URL + "/azure"),
        ):
            self.check(response, 503, "storage_unavailable")
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_text(), '{"version":1,"values":{}}')
        self.path.unlink()
        for content in (
            "CANARY",
            '{"version":1,"values":{"PATH":"CANARY"}}',
            '{"version":2,"values":{}}',
        ):
            self.path.write_text(content)
            self.check(self.put("azure"), 503, "storage_unavailable")
            self.assertEqual(self.path.read_text(), content)

    def test_failed_replace_preserves_previous_file(self):
        self.check(self.put("openai"))
        before = self.path.read_bytes()
        entries = set(self.root.iterdir())
        with patch.object(os, "replace", side_effect=OSError("CANARY")):
            self.check(self.put("gemini"), 503, "storage_unavailable")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(entries, set(self.root.iterdir()))

    def test_concurrent_updates(self):
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(self.put, KEYS))
        for response in results:
            self.check(response)
        for name, key in KEYS.items():
            self.assertEqual(
                credentials.effective_value(self.config, key), SECRETS[name]
            )

    def test_official_only_and_voice_cache(self):
        self.config.openai_endpoints["local"] = {"url": "http://localhost"}
        with patch.object(
            providers, "discover", return_value=(["alloy"], "catalog")
        ) as discover:

            def voices():
                self.check(self.client.get("/api/providers/openai/voices"))

            voices()
            voices()
            self.assertEqual(discover.call_count, 1)
            self.check(self.put("openai"))
            voices()
            self.assertEqual(discover.call_count, 2)
            self.assertEqual(
                providers.endpoint(self.config, "official").key, SECRETS["openai"]
            )
            local = providers.endpoint(self.config, "local")
            self.assertIsNone(local.discovery_key)
            self.assertEqual(local.key, "not-needed")
            # Saving the same key must also evict the cached discovery.
            self.check(self.put("openai"))
            voices()
            self.assertEqual(discover.call_count, 3)
            self.check(self.client.delete(URL + "/openai"))
            voices()
            self.assertEqual(discover.call_count, 4)

    def test_spawned_redaction(self):
        self.config.provider_factory_path = __name__ + ":CredentialProvider"
        self.check(self.put("gemini"))
        self.check(self.put("openai"))
        self.upload()
        with self.assertLogs("eta.webui", "DEBUG") as output:
            job = self.submit(dict(book_id=self.bid, tts={"id": "gemini"}))
            detail = self.wait(job["detail_url"], ("failed", "partial"))
        self.assertTrue((self.root / "planned").exists())
        self.assertTrue((self.root / "converted").exists())
        self.assertNotIn("GEMINI_API_KEY", os.environ)
        self.assertNotIn("CANARY", json.dumps(detail))
        logs = self.client.get(job["detail_url"] + "/logs")
        self.assertEqual(logs.status_code, 200)
        self.assertNotIn("CANARY", logs.text)
        expected = {
            "debug": "Gemini split chunks=3 max_chars=1000",
            "info": "Gemini chunk=1/3 chars=120",
            "warning": "Gemini retry=1/6 wait=1s code=no_audio. A repeated request may incur charges.",
        }
        events = self.client.get(job["events_url"]).text
        job_log = (self.root / "jobs" / job["job_id"] / "job.log").read_text()
        failure = next(line for line in detail["logs"] if line["message"] == "chapter_failed")
        self.assertEqual(failure["diagnostic"]["code"], "synthesis_failed")
        self.assertIn(f"ERROR:eta.webui:{job['job_id'][:10]} chapter_failed chapter=1", str(output.output))
        for text in (logs.text, job_log, events, str(output.output)):
            self.assertIn("chapter_failed", text)
            self.assertIn("synthesis_failed", text)
            self.assertNotIn("detail=", text)
        for level, msg in expected.items():
            self.assertTrue(any(
                line.get("level") == level and line["chapter_idx"] == 1 and msg in line["message"]
                for line in detail["logs"]
            ), msg)
            self.assertIn(f"[{level.upper()}]", logs.text)
            self.assertIn(f'"level": "{level}"', events)
            self.assertIn(f"{level.upper()}:eta.webui:{job['job_id'][:10]} chapter=1 {msg}", str(output.output))
            for text in (logs.text, job_log, events, str(output.output)):
                self.assertIn(msg, text)
                self.assertNotIn("CANARY", text)
                self.assertNotIn("Read chapter", text)
        with self.app.state.manager.db.read() as conn:
            for query in ("SELECT config FROM jobs", "SELECT * FROM job_events"):
                rows = [tuple(row) for row in conn.execute(query)]
                self.assertTrue(rows)
                self.assertNotIn("CANARY", repr(rows))
        for path in self.root.rglob("job.log"):
            self.assertNotIn("CANARY", path.read_text())
