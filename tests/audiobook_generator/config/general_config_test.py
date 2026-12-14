import pickle
import unittest
from dataclasses import is_dataclass
from types import SimpleNamespace

from audiobook_generator.config.general_config import GeneralConfig


class GeneralConfigTests(unittest.TestCase):
    def test_mutable_defaults_and_pickle(self):
        config = GeneralConfig(None)
        self.assertTrue(is_dataclass(config))
        self.assertEqual(config, GeneralConfig())
        self.assertEqual(config.m4b_bitrate, "64k")
        config.chapter_end = 7
        config.log_file = "job.log"
        self.assertEqual(pickle.loads(pickle.dumps(config)), config)

    def test_namespace_and_numeric_options(self):
        config = GeneralConfig(SimpleNamespace(
            piper_path="", piper_length_scale="1.25", piper_sentence_silence="0",
            piper_speaker="0", output_text=False, worker_count=0, speed="1.5",
            log_file="job.log", model_name=None,
        ))
        self.assertEqual(config.piper_path, "")
        self.assertEqual(config.piper_length_scale, 1.25)
        self.assertEqual(config.piper_sentence_silence, 0.0)
        self.assertEqual(config.piper_speaker, 0)
        self.assertEqual(config.speed, 1.5)
        self.assertIs(config.output_text, False)
        self.assertIsNone(config.model_name)
        self.assertEqual(config.worker_count, 0)
        self.assertEqual(config.log_file, "job.log")

    def test_sensitive_and_runtime_fields_omitted(self):
        config = GeneralConfig(proxy="user:secret", openai_base_url="secret", instructions="secret")
        config.api_key = "secret"
        config._cancel_event = "secret"
        self.assertNotIn("secret", str(config))
        self.assertNotIn("secret", repr(config))
