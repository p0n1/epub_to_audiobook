import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from audiobook_generator.core.cover_image import CoverImage
from audiobook_generator.core.job_manifest import fingerprint, synthesis_options
from audiobook_generator.server.app import create_app
from audiobook_generator.server.config import ServerConfig
from audiobook_generator.server.job_manager import JobManager
from audiobook_generator.server.models import CreateJobRequest, Problem
from audiobook_generator.server.providers import (
    ProfileTransport,
    build_general_config,
    choices,
    endpoint,
    fields,
    installed_models,
)
from audiobook_generator.server.security import redact_message
from audiobook_generator.server.storage import (
    open_verified_file,
    preflight,
    safe_cover,
    validate_output_subdir,
)
from audiobook_generator.server.streaming import byte_range


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.config = ServerConfig(output_root=self.temp)

    def build(self, name, options, **kwargs):
        req = CreateJobRequest(
            book_id="b", tts={"id": name, "options": options}, **kwargs
        )
        return build_general_config(self.config, req, "test.epub", self.temp)

    def test_defaults(self):
        c = self.build("edge", {})
        self.assertEqual(
            (c.language, c.voice_name, c.voice_pitch, c.break_duration),
            ("en-US", "en-US-GuyNeural", "+0Hz", 1250),
        )
        self.assertEqual(
            (c.title_mode, c.newline_mode, c.footnote_mode, c.zh_convert),
            ("auto", "double", "keep", "none"),
        )
        self.assertFalse(c.use_pydub_merge)
        self.assertEqual(
            (c.chapter_start, c.chapter_end, c.worker_count, c.m4b_bitrate),
            (1, -1, 1, "64k"),
        )
        self.assertTrue(Path(c.input_file).is_absolute())

    def test_strict_models(self):
        for body in (
            dict(chapter_indices=[]),
            dict(chapter_indices=[0]),
            dict(chapter_indices=[True]),
            dict(chapter_indices=[1.0]),
            dict(worker_count=True),
            dict(output={"m4b_bitrate": "321k"}),
            dict(parse={"remove_urls": 1}),
            dict(skip_existing=True),
            dict(tts={"options": {"speed": float("nan")}}),
        ):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                CreateJobRequest(book_id="b", **body)

    def test_edge(self):
        os.environ["EDGE_PROXY"] = "http://operator"
        c = self.build(
            "edge",
            dict(language="zh-cn", voice_rate=-50, voice_volume=30, voice_pitch=4),
            output={"force_reencode_merge": True},
        )
        self.assertEqual(
            (c.voice_name, c.voice_rate, c.voice_volume, c.voice_pitch, c.proxy),
            ("zh-CN-YunxiNeural", "-50%", "+30%", "+4Hz", "http://operator"),
        )
        self.assertTrue(c.use_pydub_merge)
        for options in (
            {"voice_name": "zh-CN-YunxiNeural"},
            {"voice_rate": 101},
            {"voice_rate": True},
            {"voice_pitch": 1.0},
            {"break_duration": 5001},
            {"proxy": "http://other"},
        ):
            with self.assertRaises(Problem):
                self.build("edge", options)

    def test_azure(self):
        with self.assertRaises(Problem):
            self.build("azure", {})
        os.environ.update(MS_TTS_KEY="key", MS_TTS_REGION="westus")
        c = self.build("azure", {"language": "zh-CN-GUANGXI"})
        self.assertTrue(c.voice_name.lower().startswith("zh-cn-guangxi-"))
        with self.assertRaises(Problem):
            self.build(
                "azure",
                {"output_format": "raw-16khz-16bit-mono-pcm"},
                output={"output_m4b": True},
            )

    def test_endpoint_isolation(self):
        os.environ.update(
            OPENAI_API_KEY="official-key",
            OPENAI_COMPATIBLE_API_KEY="compatible",
            OPENAI_BASE_URL="https://custom.example/v1",
            ETA_OPENAI_ENDPOINTS=json.dumps(
                [dict(id="local", url="http://127.0.0.1:8880/v1", preset="kokoro")]
            ),
        )
        self.config = ServerConfig.from_env(output_root=self.temp)
        c = self.build("openai", dict(endpoint_id="local"))
        self.assertEqual(
            (c.model_name, c.voice_name, c._openai_endpoint.key),
            ("tts-1", "af_bella", "not-needed"),
        )
        self.assertEqual(self.build("openai", {})._openai_endpoint.key, "official-key")
        self.assertEqual(
            self.build(
                "openai", dict(endpoint_id="env-default")
            )._openai_endpoint.discovery_key,
            "compatible",
        )
        for options in (
            dict(endpoint_id="https://example.org"),
            dict(openai_base_url="http://other"),
            dict(speed=4.1),
            dict(model_name="tts-1", instructions="read"),
        ):
            with self.assertRaises(Problem):
                self.build("openai", options)
        for value in (
            "http://user:pass@example.org",
            "http://host/?x=1",
            "file:///tmp",
        ):
            with self.assertRaises(ValueError):
                ServerConfig(openai_endpoints={"local": value})

    def test_local_billing_requires_a_local_preset_host(self):
        from audiobook_generator.config.general_config import GeneralConfig
        from audiobook_generator.tts_providers.openai_tts_provider import (
            OpenAITTSProvider,
        )

        for host, local in (
            ("[fd00::1]", False),
            ("localhost", True),
            ("127.0.0.1", True),
            ("[::1]", True),
            ("10.2.3.4", False),
            ("172.31.0.1", False),
            ("192.168.1.2", False),
            ("kokoro", True),
            ("localai", False),
            ("172.32.0.1", False),
            ("tts.example.org", False),
        ):
            with self.subTest(host=host):
                self.config.openai_endpoints["test"] = dict(
                    url=f"http://{host}/v1", preset="kokoro", allow_private=True
                )
                web = endpoint(self.config, "test")
                cli = OpenAITTSProvider(GeneralConfig(
                    preview=True, openai_base_url=web.url, openai_preset="kokoro"
                ))
                self.assertEqual(web.local_preset, local)
                self.assertEqual(cli.endpoint.local_preset, web.local_preset)
                self.assertEqual(cli.get_cost_estimate(100).kind, "free" if local else "unknown")

    def test_destination_policy(self):
        with ProfileTransport({"url": "https://example.org/v1"}) as transport:
            with self.assertRaises(ValueError):
                transport.handle_request(
                    httpx.Request("GET", "https://other.org/v1/audio/voices")
                )
            with (
                patch(
                    "socket.getaddrinfo",
                    return_value=[(0, 0, 0, 0, ("169.254.169.254", 443))],
                ),
                self.assertRaises(ValueError),
            ):
                transport.handle_request(
                    httpx.Request("GET", "https://example.org/v1/audio/voices")
                )

    def test_gemini(self):
        os.environ["GOOGLE_API_KEY"] = "secret"
        model = next(
            f for f in fields(self.config, "gemini") if f["key"] == "model_name"
        )
        self.assertTrue(model["allow_custom"])
        self.assertIn("gemini-3.8-flash-tts", model["enum"])
        self.assertIn("gemini-3.8-flash-lite-tts", model["enum"])
        self.assertEqual(
            self.build("gemini", {"model_name": "custom-tts"}).model_name, "custom-tts"
        )
        self.assertEqual(self.build("gemini", {}).voice_name, "Kore")
        self.assertEqual(
            self.build("gemini", {"voice_name": "Custom"}).voice_name, "Custom"
        )
        for language, limit in (("ja", 300), ("en-US", 1000)):
            self.build(
                "gemini", dict(language=language, instructions="x" * (limit - 1))
            )
            with self.assertRaises(Problem):
                self.build("gemini", dict(language=language, instructions="x" * limit))

    def test_managed_piper_environment(self):
        from audiobook_generator.server.worker import managed_piper

        self.config = ServerConfig(output_root=self.temp, allow_piper_docker=True)
        os.environ["PIPER_DOCKER_IMAGE"] = (
            "lscr.io/linuxserver/piper@sha256:" + "a" * 64
        )
        general = self.build(
            "piper", dict(piper_length_scale=1.25, piper_noise_scale=0.0)
        )
        with (
            patch(
                "audiobook_generator.utils.docker_helper.get_docker_client"
            ) as client,
            patch("audiobook_generator.utils.docker_helper.wait_until_initialised"),
        ):
            run = client.return_value.containers.run
            run.return_value.attrs = {
                "NetworkSettings": {"Ports": {"10200/tcp": [{"HostPort": "12345"}]}}
            }
            with managed_piper(self.config, general, {"run_id": "r_one"}, None):
                self.assertEqual(
                    run.call_args.kwargs["environment"],
                    {
                        "PIPER_VOICE": general.model_name,
                        "PIPER_SPEAKER": "0",
                        "PIPER_LENGTH": "1.25",
                        "PIPER_NOISE": "0.0",
                        "PIPER_NOISEW": "0.333",
                    },
                )
            self.assertEqual(run.call_args.kwargs["labels"], {"eta.run": "r_one"})
            run.return_value.remove.assert_called_once_with(force=True, v=True)

    def test_linuxserver_retry_preserves_legacy_silence_fingerprint(self):
        self.config = ServerConfig(output_root=self.temp, allow_piper_docker=True)
        os.environ["PIPER_DOCKER_IMAGE"] = "linuxserver/piper@sha256:" + "a" * 64
        defaults = synthesis_options(self.build("piper", {}), None)
        for silence in (0, 0.75, 2):
            with self.subTest(silence=silence):
                options = {"piper_sentence_silence": silence}
                with self.assertRaises(Problem):
                    self.build("piper", options)
                req = CreateJobRequest(book_id="b", tts={"id": "piper", "options": options})
                retry = build_general_config(
                    self.config, req, "test.epub", self.temp, skip_existing=True
                )
                self.assertEqual(
                    fingerprint(synthesis_options(retry, None)), fingerprint(defaults | options)
                )

    def test_piper_docker_silence_support(self):
        self.config = ServerConfig(output_root=self.temp, allow_piper_docker=True)
        os.environ["PIPER_DOCKER_IMAGE"] = "linuxserver/piper@sha256:" + "a" * 64
        self.assertNotIn(
            "piper_sentence_silence", {f["key"] for f in fields(self.config, "piper")}
        )
        self.assertEqual(self.build("piper", {}).piper_sentence_silence, 0.2)
        self.build("piper", dict(piper_sentence_silence=0.2))  # Saved WebUI request
        with self.assertRaises(Problem):
            self.build("piper", dict(piper_sentence_silence=0))
        os.environ["PIPER_DOCKER_IMAGE"] = "custom/piper@sha256:" + "b" * 64
        self.assertEqual(
            self.build("piper", dict(piper_sentence_silence=0)).piper_sentence_silence,
            0,
        )

    def test_piper(self):
        with self.assertRaises(Problem):
            self.build("piper", {})
        os.environ["PIPER_HOST"] = "server"
        self.assertEqual(self.build("piper", {}).output_format, "mp3")
        with self.assertRaises(Problem):
            self.build("piper", dict(voice_name="voice"))
        del os.environ["PIPER_HOST"]
        os.environ.update(PIPER_PATH="/bin/piper", PIPER_MODEL_DIR=str(self.temp))
        model = self.temp / "custom.onnx"
        model.write_bytes(b"model")
        side = self.temp / "custom.onnx.json"
        side.write_text('{"num_speakers":2}')
        identifier = next(iter(installed_models()))
        self.assertEqual(
            self.build("piper", dict(model_id=identifier, piper_speaker=1)).model_name,
            str(model.resolve()),
        )
        for values in (
            dict(model_name=str(model)),
            dict(piper_path="/bin/piper"),
            dict(model_id=identifier, piper_speaker=2),
        ):
            with self.assertRaises(Problem):
                self.build("piper", values)
        speakers = choices(
            self.config,
            "piper",
            "speakers",
            dict(language="zh_CN", voice_name="huayan", quality="medium"),
        )
        self.assertEqual(speakers["items"][0]["value"], 0)
        side.unlink()
        side.symlink_to(model)
        self.assertFalse(installed_models())

    def test_output_names(self):
        for name in (
            "",
            ".",
            "..",
            "a..b",
            ".eta_server",
            "a/b",
            "a\\b",
            "CON.txt",
            "COM1",
            "LPT².txt",
            "CONOUT$",
            "x\x80y",
            "c:",
            "x\x00",
            "end.",
            " /",
        ):
            with self.assertRaises(Problem):
                validate_output_subdir(name)
        self.assertEqual(validate_output_subdir("我的书"), "我的书")

    def test_killed_piper_cleanup_is_scoped_to_one_run(self):
        from audiobook_generator.server.worker import cleanup_piper

        owned = Mock(labels={"eta.run": "r_one"})
        other = Mock(labels={"eta.run": "r_two"})
        with patch(
            "audiobook_generator.utils.docker_helper.get_docker_client"
        ) as client:
            listing = client.return_value.containers.list
            listing.return_value = [owned, other]
            cleanup_piper("r_one")
            listing.assert_called_once_with(
                all=True, filters={"label": "eta.run=r_one"}
            )
        owned.remove.assert_called_once_with(force=True, v=True)
        other.remove.assert_not_called()

    def test_no_follow(self):
        (self.temp / "real").write_bytes(b"data")
        (self.temp / "link").symlink_to("real")
        for name in ("..", "../real", "link", "/secret", "missing"):
            with self.assertRaises(Problem):
                open_verified_file(self.temp, name)
        with open_verified_file(self.temp, "real") as handle:
            (self.temp / "real").rename(self.temp / "other")
            (self.temp / "real").write_bytes(b"new")
            self.assertEqual(handle.read(), b"data")

    def test_hostile_zip(self):
        for name, content in (
            ("../file", "a"),
            ("/absolute", "b"),
            ("bomb", "x" * 1000000),
            ("x", "<!ENTITY test>"),
            ("META-INF/container.xml", "<empty/>"),
        ):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(name, content)
            with self.assertRaises((ValueError, KeyError, AttributeError)):
                preflight(data)

    def test_preflight_checks_the_package_ebooklib_will_read(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr(
                "META-INF/container.xml",
                """
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                  <rootfiles>
                    <rootfile full-path="first.opf" media-type="application/oebps-package+xml"/>
                    <rootfile full-path="last.opf" media-type="application/oebps-package+xml"/>
                  </rootfiles>
                </container>""",
            )
            z.writestr(
                "first.opf",
                """
                <package><manifest><item id="a" href="a.xhtml"/></manifest>
                <spine><itemref idref="a"/></spine></package>""",
            )
            z.writestr("a.xhtml", "<html/>")
            z.writestr("last.opf", "<package/>")
        with self.assertRaisesRegex(ValueError, "invalid spine"):
            preflight(data)

    def test_cover_decoding(self):
        for raw in (b"<svg/>", b"<html>", b"GIF89a", b"\xff\xd8bad"):
            self.assertIsNone(safe_cover(CoverImage(raw, "image/jpeg")))
        buf = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buf, "PNG")
        cover = safe_cover(CoverImage(buf.getvalue(), "image/svg+xml"))
        self.assertEqual(cover.mime, "image/jpeg")
        self.assertTrue(cover.data.startswith(b"\xff\xd8"))

    def test_redaction(self):
        for value in (
            "api_key=CANARY",
            "Bearer CANARY",
            "https://user:CANARY@local",
            "/tmp/CANARY",
            "sk-CANARY",
        ):
            self.assertNotIn("CANARY", redact_message(value))

    def test_ranges(self):
        self.assertEqual(byte_range("bytes=-500", 10), (0, 9))
        self.assertIsNone(byte_range("units=0-1", 10))
        for val in ("-1", "0-", "0-0", "-0"):
            with self.assertRaises(ValueError):
                byte_range("bytes=" + val, 0)


class HttpPolicyTests(unittest.TestCase):
    def setup_client(self, root_path="", **kw):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = ServerConfig(output_root=self.root, **kw)
        self.app = create_app(self.config)
        self.origin = "https://localhost:7860"
        self.client = self.enterContext(
            TestClient(self.app, base_url=self.origin, root_path=root_path)
        )
        self.csrf = self.client.get("/api/auth/status").json()["csrf_token"]
        return self.client

    def test_no_token(self):
        static_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        c = self.setup_client(static_dir=static_dir)
        self.assertEqual(
            c.get("/api/health", headers={"host": "evil"}).status_code, 400
        )
        for headers in (
            {},
            {"Origin": "null", "X-ETA-CSRF": self.csrf},
            {"Origin": self.origin},
            {"X-ETA-CSRF": self.csrf},
        ):
            self.assertEqual(c.post("/api/books", headers=headers).status_code, 403)
        r = c.get("/api/providers")
        self.assertEqual(len(r.json()["providers"]), 5)
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(
            c.get("/api/providers/openai/voices?url=http://evil").status_code, 422
        )
        self.assertIn("UI not built", c.get("/").text)
        for url in (
            "/assets/missing.js",
            "/api/unmatched",
            "/.eta_server/jobs.db",
            "/docs",
            "/redoc",
            "/openapi.json",
        ):
            self.assertEqual(c.get(url).status_code, 404)

    def test_validation_fields(self):
        c = self.setup_client(auth_token="secret")
        c.headers["Authorization"] = "Bearer secret"

        def check(response, field):
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("CANARY", response.text)
            error = response.json()["error"]
            self.assertEqual(error["code"], "invalid_request")
            self.assertEqual(error["field"], field)

        check(c.post("/api/jobs", json={"book_id": "b"}), "idempotency-key")
        c.headers["Idempotency-Key"] = "test"
        for body, field in (
            ({"worker_count": "CANARY"}, "worker_count"),
            ({"chapter_indices": ["CANARY"]}, "chapter_indices"),
            ({"output_subdir": "CANARY" * 20}, "output_subdir"),
            ({"output": {"m4b_bitrate": "CANARY"}}, "m4b_bitrate"),
            ({"CANARY_key": "CANARY"}, None),
            ({"provider": "CANARY"}, None),
            ({"parse": {"CANARY_key": 1}}, None),
            ({"tts": {"options": {"worker_count": ["CANARY"]}}}, None),
        ):
            with self.subTest(field=field, body=body):
                check(c.post("/api/jobs", json={"book_id": "b", **body}), field)
        check(
            c.post(
                "/api/jobs",
                content=b'{"CANARY":',
                headers={"Content-Type": "application/json"},
            ),
            None,
        )
        check(
            c.put(
                "/api/settings/credentials",
                json={"provider": "CANARY", "values": {"key": "CANARY"}},
            ),
            "provider",
        )
        with patch.object(
            self.app.state.manager, "list_jobs", side_effect=ValueError("CANARY")
        ):
            check(c.get("/api/jobs"), None)

    def test_bearer(self):
        c = self.setup_client(auth_token="secret")
        for path in (
            "providers",
            "jobs",
            "books",
            "jobs/x/logs",
            "jobs/x/logs?download=true",
            "jobs/x/events",
            "jobs/x/archive.zip",
            "jobs/x/artifacts/a",
            "books/b/cover",
        ):
            self.assertEqual(c.get("/api/" + path).status_code, 401)
        c.headers["Authorization"] = "Bearer secret"
        self.assertEqual(c.get("/api/jobs").json(), [])
        response = c.post("/api/jobs", json={"bogus": "CANARY"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("CANARY", response.text)
        self.assertEqual(
            set(response.json()["error"]),
            {"request_id", "retryable", "code", "message", "field"},
        )

    def test_prefixed_api_uses_same_auth_as_router(self):
        client = self.setup_client(auth_token="secret", root_path="/prefix")
        path = "/prefix/api/jobs"
        self.assertEqual(client.get(path).status_code, 401)
        client.headers["Authorization"] = "Bearer secret"
        self.assertEqual(client.get(path).json(), [])
        self.assertEqual(client.get(path).headers["cache-control"], "no-store")
        self.assertEqual(client.get(path + "?unexpected=1").status_code, 422)

    def test_session(self):
        c = self.setup_client(auth_token="secret")
        c.headers.update({"Origin": self.origin, "X-ETA-CSRF": self.csrf})
        login = c.post("/api/auth/login", json={"token": "secret"})
        for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
            self.assertIn(flag, login.headers["set-cookie"])
        sid = c.cookies.get("eta_session")
        self.assertTrue(c.get("/api/auth/status").json()["authenticated"])
        self.assertEqual(
            c.get("/api/jobs", headers={"Authorization": "Bearer other"}).status_code,
            401,
        )
        self.assertEqual(c.post("/api/auth/logout").status_code, 403)
        c.headers["X-ETA-CSRF"] = login.json()["csrf_token"]
        self.assertEqual(c.post("/api/auth/logout").status_code, 200)
        self.assertEqual(
            c.get("/api/jobs", headers={"Cookie": "eta_session=" + sid}).status_code,
            401,
        )

    def test_throttle(self):
        c = self.setup_client(auth_token="secret")
        for i in range(9):
            response = c.post(
                "/api/auth/login",
                headers={"Origin": self.origin, "X-ETA-CSRF": self.csrf},
                json={"token": "CANARY"},
            )
            self.assertEqual(response.status_code, 401 if i < 8 else 429)
            self.assertNotIn("CANARY", response.text)

    def test_ingress(self):
        c = self.setup_client(max_upload_mb=1)
        c.headers.update({"Origin": self.origin, "X-ETA-CSRF": self.csrf})
        self.assertEqual(c.post("/api/books", content=b"bad").status_code, 415)
        self.assertEqual(
            c.post(
                "/api/books", files={"file": ("x", b"x" * ((1 << 20) + 1))}
            ).status_code,
            413,
        )
        self.assertEqual(
            c.post("/api/books", files={"file": ("x", b"not a zip")}).status_code, 422
        )
        self.assertFalse(list((self.config.data_dir / "staging").iterdir()))

    def test_lock_wal_and_rollback(self):
        self.setup_client()
        with self.assertRaises(RuntimeError):
            JobManager(self.config).start()
        db = self.app.state.manager.db

        def fail(conn):
            conn.execute("INSERT INTO sessions VALUES('1','csrf',0)")
            raise OSError("full")

        with self.assertRaises(OSError):
            db.write(fail)
        with db.read() as conn:
            self.assertEqual(conn.execute("pragma journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("pragma foreign_keys").fetchone()[0], 1)
            self.assertFalse(conn.execute("SELECT * FROM sessions").fetchall())


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_revoked_download_stops_and_releases_lease(self):
        from contextlib import ExitStack

        from starlette.requests import ClientDisconnect

        from audiobook_generator.server.streaming import ManagedStream

        app = Mock()
        app.state.auth.config.auth_token = "secret"
        app.state.auth.session.return_value = None
        scope = dict(
            type="http",
            app=app,
            asgi={"spec_version": "2.4"},
            headers=[(b"cookie", b"eta_session=revoked")],
        )
        cleanup = ExitStack()
        release = Mock()
        cleanup.callback(release)
        messages = []

        async def send(message):
            messages.append(message)

        stream = ManagedStream(iter([b"private"]), cleanup, media_type="audio/mp4")
        with self.assertRaises(ClientDisconnect):
            await stream(scope, None, send)
        self.assertFalse(any(message.get("body") for message in messages))
        release.assert_called_once()
