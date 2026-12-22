import json
import unittest
from zipfile import BadZipFile

from lxml.etree import XMLSyntaxError

from audiobook_generator.book_parsers.base_book_parser import MissingOpenCC
from audiobook_generator.core.audio_tools import AudioToolsUnavailable
from audiobook_generator.core.diagnostics import (
    InvalidEpubError,
    InvalidPiperModelError,
    diagnostic_advice,
    planning_diagnostic,
    safe_diagnostic,
)
from audiobook_generator.core.job_manifest import ManifestConflict, UnsafeDefaultOutput
from audiobook_generator.server.models import Diagnostic


class DiagnosticTests(unittest.TestCase):
    base = {"code": "planning_failed", "stage": "planning", "retryable": False}

    def test_safe_diagnostic_planning_allowlist_and_legacy_shape(self):
        legacy = {"code": "planning_failed", "stage": "planning", "retryable": False}
        self.assertEqual(safe_diagnostic(legacy), legacy)
        for subcode in (
            "invalid_epub", "missing_opencc", "manifest_conflict", "unsafe_default_output",
            "audio_tools_unavailable", "unsupported_input", "invalid_model",
        ):
            with self.subTest(subcode=subcode):
                self.assertEqual(safe_diagnostic(self.base | {"subcode": subcode})["subcode"], subcode)
        fields = ["language", "voice_name"]
        self.assertEqual(
            safe_diagnostic(self.base | {"subcode": "manifest_conflict", "changed_fields": fields}),
            self.base | {"subcode": "manifest_conflict", "changed_fields": fields},
        )
        invalid = (
            self.base | {"subcode": "secret"},
            {"code": "timeout", "stage": "synthesis", "retryable": True, "subcode": "invalid_epub"},
            self.base | {"subcode": "manifest_conflict", "changed_fields": ["secret"]},
            self.base | {"subcode": "manifest_conflict", "changed_fields": ["voice_name", "language"]},
            self.base | {"subcode": "manifest_conflict", "changed_fields": ["language", "language"]},
            self.base | {"detail": "secret"},
            self.base | {"subcode": ["invalid_epub"]},
        )
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(safe_diagnostic(value))

    def test_invalid_model_diagnostic_omits_private_path(self):
        result = planning_diagnostic(InvalidPiperModelError("/private/secret.onnx"))
        self.assertEqual(result, self.base | {"subcode": "invalid_model"})
        self.assertEqual(safe_diagnostic(result), result)
        self.assertIsNone(safe_diagnostic(result | {"changed_fields": ["model_name"]}))
        advice = diagnostic_advice(result["code"], result["subcode"])
        self.assertIn("--model_name", advice)
        self.assertIn("--list_voices", advice)

    def test_planning_diagnostic_maps_without_exception_text(self):
        cases = [
            (InvalidEpubError("private"), "invalid_epub"),
            (XMLSyntaxError("private", 1, 1, 1), "invalid_epub"),
            (BadZipFile("/tmp/private.epub"), "invalid_epub"),
            (MissingOpenCC("private"), "missing_opencc"),
            (UnsafeDefaultOutput(), "unsafe_default_output"),
            (AudioToolsUnavailable("private"), "audio_tools_unavailable"),
            (FileNotFoundError("/tmp/private"), "unsupported_input"),
            (NotImplementedError("private"), "unsupported_input"),
        ]
        for exc, subcode in cases:
            with self.subTest(subcode=subcode):
                self.assertEqual(planning_diagnostic(exc)["subcode"], subcode)
        conflict = planning_diagnostic(ManifestConflict("private", changed_fields=("voice_name", "secret")))
        self.assertEqual(conflict["subcode"], "manifest_conflict")
        self.assertEqual(conflict["changed_fields"], ["voice_name"])
        unknown = planning_diagnostic(RuntimeError("secret /tmp/x"))
        self.assertEqual(unknown, self.base)
        self.assertNotIn("secret", json.dumps(unknown))

    def test_diagnostic_serialization_omits_optional_legacy_fields(self):
        old = Diagnostic(code="planning_failed", stage="planning", retryable=False, chapter_idx=None)
        self.assertNotIn("subcode", old.model_dump())
        self.assertNotIn("changed_fields", old.model_dump())
        current = Diagnostic(
            code="planning_failed", stage="planning", retryable=False, chapter_idx=None,
            subcode="manifest_conflict", changed_fields=["language"],
        )
        self.assertEqual(current.model_dump()["subcode"], "manifest_conflict")
        self.assertEqual(json.loads(current.model_dump_json())["changed_fields"], ["language"])
