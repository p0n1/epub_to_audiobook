"""Compare the offline OpenAPI components to the hand-written TypeScript fields."""

import re
import tempfile
import unittest
from pathlib import Path

from audiobook_generator.server.app import create_app
from audiobook_generator.server.config import ServerConfig

TYPES = Path(__file__).resolve().parents[3] / "frontend/src/api/types.ts"

CONTRACTS = {
    "QuoteResponse": "Quote",
    "Cost": "Quote.cost_estimate",
    "InspectionResponse": "Inspection",
    "Chapter": "Inspection.chapters",
    "BookSummary": "BookSummary",
    "BookUploadResponse": "Upload",
    "InspectRequest": "InspectRequest",
    "TTS": "InspectRequest.tts",
    "QuoteRequest": "QuoteRequest",
    "CreateJobRequest": "CreateRequest",
    "RetryJobRequest": "RetryRequest",
    "ParseOptions": "ParseOptions",
    "OutputOptions": "OutputOptions",
    "JobSummary": "Job",
    "JobDetail": "Detail",
    "JobConfigSnapshot": "JobConfigSnapshot",
    "ChapterStatusInfo": "Detail.chapters",
    "LogEntry": "LogEntry",
    "Diagnostic": "Diagnostic",
    "ArtifactInfo": "Artifact",
    "Error": "Problem",
    "HealthResponse": "Health",
    "AuthStatusResponse": "Auth",
    "ProviderInfo": "Provider",
    "FormatInfo": "Provider.formats",
    "OptionsSchema": "Provider.options_schema",
    "OptionField": "OptionField",
    "ChoiceSource": "OptionField.choices",
    "ChoicesResponse": "Choices",
    "Choice": "Choices.items",
    "CredentialsStatusResponse": "CredentialsStatusResponse",
    "ProviderCredentialStatus": "ProviderCredentialStatus",
    "CredentialFieldStatus": "CredentialFieldStatus",
    "UpdateCredentialsRequest": "UpdateCredentialsRequest",
}


def typescript_fields(source):
    # Match quoted literals first so comment markers inside them survive.
    source = re.sub(
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|//[^\r\n]*|/\*.*?\*/""",
        lambda match: match[1] or " ",
        source,
        flags=re.DOTALL,
    )
    # Interfaces end at an unindented brace. Extract inline objects separately
    # so their members never count as fields on the enclosing interface.
    interfaces = re.compile(
        r"^export interface (\w+)(?: extends ([\w, ]+))?\s*\{(.*?)^\}",
        re.MULTILINE | re.DOTALL,
    )
    members = re.compile(r"(?:^|;)\s*(\w+)\??\s*:")
    fields = {}
    bases = {}
    for name, parents, body in interfaces.findall(source):
        bases[name] = re.findall(r"\w+", parents)
        for key, inner in re.findall(r"(\w+)\??\s*:\s*\{([^{}]*)\}", body):
            fields[f"{name}.{key}"] = set(members.findall(inner))
        fields[name] = set(members.findall(re.sub(r"\{[^{}]*\}", "{}", body)))

    def inherited(name):
        return fields[name].union(*(inherited(base) for base in bases.get(name, ())))

    return {name: inherited(name) for name in fields}


class OpenAPIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as root:
            app = create_app(ServerConfig(output_root=Path(root)))
            cls.schemas = app.openapi()["components"]["schemas"]
        cls.source = TYPES.read_text(encoding="utf-8")
        cls.fields = typescript_fields(cls.source)

    def assert_contract(self, schema, properties):
        interface = CONTRACTS[schema]
        self.assertSetEqual(
            set(properties),
            self.fields[interface],
            f"OpenAPI {schema} vs TS {interface}",
        )

    def test_field_parity(self):
        for schema, interface in CONTRACTS.items():
            with self.subTest(schema=schema, interface=interface):
                self.assert_contract(schema, self.schemas[schema]["properties"])

    def test_error_envelope(self):
        # The client unwraps .error before consuming the TS Problem interface.
        properties = self.schemas["ErrorResponse"]["properties"]
        self.assertEqual(set(properties), {"error"})
        self.assertEqual(properties["error"]["$ref"], "#/components/schemas/Error")

    def test_provider_catalog_envelope(self):
        properties = self.schemas["ProviderCatalogResponse"]["properties"]
        self.assertEqual(set(properties), {"providers", "version"})
        self.assertEqual(properties["version"]["type"], "integer")
        self.assertEqual(properties["providers"]["type"], "array")
        self.assertEqual(
            properties["providers"]["items"]["$ref"],
            "#/components/schemas/ProviderInfo",
        )

    def test_comment_before_worker_count(self):
        self.fields = typescript_fields(
            self.source.replace(
                "worker_count:", "/* parallel workers */ worker_count:", 1
            )
        )
        self.assert_contract(
            "CreateJobRequest", self.schemas["CreateJobRequest"]["properties"]
        )

    def test_detects_extra_field_after_trailing_comment(self):
        self.fields = typescript_fields(
            self.source.replace(
                "worker_count: number;",
                "worker_count: number; // workers\n  extra: string;",
                1,
            )
        )
        with self.assertRaisesRegex(AssertionError, "'extra'"):
            self.assert_contract(
                "CreateJobRequest", self.schemas["CreateJobRequest"]["properties"]
            )

    def test_comment_markers_in_strings(self):
        source = """export interface Example {
  url: "https://example.org"; path: '/*'; other: '*/';
}
"""
        self.assertEqual(typescript_fields(source)["Example"], {"url", "path", "other"})

    def test_detects_renamed_field(self):
        properties = set(self.schemas["CreateJobRequest"]["properties"])
        properties.remove("worker_count")
        properties.add("renamed_worker_count")
        with self.assertRaises(AssertionError) as failure:
            self.assert_contract("CreateJobRequest", properties)
        for expected in (
            "CreateJobRequest",
            "'worker_count'",
            "'renamed_worker_count'",
        ):
            self.assertIn(expected, str(failure.exception))
