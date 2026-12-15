"""Unit tests for structured_json_partial_streamer."""
import io
import json
import unittest
from contextlib import redirect_stdout

from structured_json_partial_streamer import (
    PartialJsonError,
    StreamingJsonParser,
    repair_partial_json,
)
from structured_json_partial_streamer.cli import main


class TestStructuredJsonPartialStreamer(unittest.TestCase):
    def test_streaming_chunks_produce_valid_snapshots(self) -> None:
        parser = StreamingJsonParser()
        s1 = parser.feed('{"name": "ali')
        self.assertIsNotNone(s1)
        self.assertEqual(s1.parsed_value, {"name": "ali"})
        self.assertFalse(s1.is_complete)

        s2 = parser.feed('ce", "tags": ["llm", "rag')
        self.assertEqual(s2.parsed_value, {"name": "alice", "tags": ["llm", "rag"]})

        s3 = parser.feed('"], "ok": tr')
        self.assertEqual(s3.parsed_value, {"name": "alice", "tags": ["llm", "rag"], "ok": True})

        s4 = parser.feed("ue}")
        self.assertTrue(s4.is_complete)
        self.assertAlmostEqual(s4.completion_confidence, 1.0)

    def test_escapes_trailing_commas_and_dangling_keys(self) -> None:
        snap1 = repair_partial_json('{"msg": "hi\\u00')
        self.assertEqual(snap1.parsed_value, {"msg": "hi"})

        snap2 = repair_partial_json('{"a": 1, "b": ')
        self.assertEqual(snap2.parsed_value, {"a": 1})

        snap3 = repair_partial_json('{"a": 1, "b": ', incomplete_key_policy="null")
        self.assertEqual(snap3.parsed_value, {"a": 1, "b": None})

        snap4 = repair_partial_json('```json\n{"arr": [1, 2, ')
        self.assertEqual(snap4.parsed_value, {"arr": [1, 2]})

    def test_validation_errors(self) -> None:
        with self.assertRaises(PartialJsonError):
            repair_partial_json("   ")
        with self.assertRaises(PartialJsonError):
            StreamingJsonParser(incomplete_key_policy="invalid")

    def test_cli_demo(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["snapshots"][-1]["snapshot"]["is_complete"])


if __name__ == "__main__":
    unittest.main()
