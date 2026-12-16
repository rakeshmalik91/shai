"""Ollama context-length handling.

Regression coverage for the local-Ollama HTTP 400 ("the prompt is longer
than the context length currently available to the model"): Ollama's
OpenAI-compatible endpoint ignores num_ctx and loads models at 4096
tokens by default, so Shai must (a) resolve an effective context limit,
(b) budget history compaction by tokens, (c) talk to the native
``/api/chat`` endpoint with ``options.num_ctx``, and (d) detect overflow
errors for compact-and-retry.
"""

import io
import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402  (engine runtime namespace via agent.py shim)
from modules import context_meter  # noqa: E402
from modules.context_meter import (  # noqa: E402
    fetch_ollama_context_length,
    history_char_budget,
    is_context_overflow_error,
    resolve_context_limit,
)

from modules.ui.chat_runtime import _sanitize_ollama_history  # noqa: E402


class ResolveContextLimitTests(unittest.TestCase):
    def setUp(self):
        context_meter._OLLAMA_CONTEXT_CACHE.clear()

    def tearDown(self):
        context_meter._OLLAMA_CONTEXT_CACHE.clear()

    def test_configured_limit_wins_for_any_provider(self):
        config = {"models": {"ollama::qwen3.5:4b": {"context_window": 8192}}}
        with mock.patch.object(
            context_meter, "fetch_ollama_context_length", return_value=262144
        ):
            self.assertEqual(
                resolve_context_limit("ollama", "qwen3.5:4b", config), 8192
            )

    def test_ollama_fetched_max_is_capped(self):
        with mock.patch.object(
            context_meter, "fetch_ollama_context_length", return_value=262144
        ):
            self.assertEqual(
                resolve_context_limit("ollama", "qwen3.5:4b", {}), 32768
            )

    def test_ollama_small_model_max_respected(self):
        with mock.patch.object(
            context_meter, "fetch_ollama_context_length", return_value=2048
        ):
            self.assertEqual(resolve_context_limit("ollama", "old:1b", {}), 2048)

    def test_ollama_unknown_model_falls_back_to_4096_default(self):
        with mock.patch.object(
            context_meter, "fetch_ollama_context_length", return_value=None
        ):
            self.assertEqual(
                resolve_context_limit("ollama", "missing:model", {}), 4096
            )

    def test_non_ollama_unknown_stays_unknown(self):
        self.assertIsNone(resolve_context_limit("openai", "unknown-model", {}))


class FetchOllamaContextLengthTests(unittest.TestCase):
    def setUp(self):
        context_meter._OLLAMA_CONTEXT_CACHE.clear()

    def tearDown(self):
        context_meter._OLLAMA_CONTEXT_CACHE.clear()

    def test_parses_model_info_context_length_and_caches(self):
        payload = {"model_info": {"qwen35.context_length": 262144}}

        class FakeResponse:
            def read(self):
                return json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch.object(
            context_meter.urllib.request, "urlopen", return_value=FakeResponse()
        ) as urlopen:
            self.assertEqual(
                fetch_ollama_context_length("qwen3.5:4b", "http://127.0.0.1:11434/v1"),
                262144,
            )
            # Second call is served from cache (no extra HTTP request).
            self.assertEqual(
                fetch_ollama_context_length("qwen3.5:4b", "http://127.0.0.1:11434/v1"),
                262144,
            )
        urlopen.assert_called_once()
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/show")

    def test_native_base_url_strips_v1(self):
        self.assertEqual(
            context_meter.ollama_native_base_url("http://127.0.0.1:11434/v1"),
            "http://127.0.0.1:11434",
        )
        self.assertEqual(
            context_meter.ollama_native_base_url("http://host:11434/v1/"),
            "http://host:11434",
        )


class HistoryCharBudgetTests(unittest.TestCase):
    def test_unknown_limit_keeps_safeguard_budget(self):
        self.assertEqual(history_char_budget(None, 90000), 90000)

    def test_small_context_shrinks_budget(self):
        budget = history_char_budget(4096, 90000)
        self.assertEqual(budget, 9830)
        self.assertLess(budget, 90000)

    def test_large_context_keeps_safeguard_cap(self):
        self.assertEqual(history_char_budget(128000, 90000), 90000)


class ContextOverflowDetectionTests(unittest.TestCase):
    def test_detects_ollama_message(self):
        error = (
            'API error 400: {"error":{"message":"the prompt is longer than '
            'the context length currently available to the model"}}'
        )
        self.assertTrue(is_context_overflow_error(error))

    def test_detects_openai_and_anthropic_variants(self):
        self.assertTrue(is_context_overflow_error(
            "maximum context length is 8192 tokens, prompt contains 9000 tokens"
        ))
        self.assertTrue(is_context_overflow_error(
            "prompt is too long: 250000 tokens > 200000 maximum"
        ))

    def test_does_not_misclassify_other_errors(self):
        self.assertFalse(is_context_overflow_error("rate limit exceeded"))
        self.assertFalse(is_context_overflow_error("invalid tool call provided"))
        self.assertFalse(is_context_overflow_error(None))


class NativeOllamaRequestTests(unittest.TestCase):
    def setUp(self):
        self._orig_provider = agent.PROVIDER
        self._orig_model = agent.MODEL
        agent.PROVIDER = "ollama"
        agent.MODEL = "qwen3.5:4b"

    def tearDown(self):
        agent.PROVIDER = self._orig_provider
        agent.MODEL = self._orig_model

    def test_native_request_sends_num_ctx_and_transforms_response(self):
        native_payload = {
            "model": "qwen3.5:4b",
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "read_file",
                        "arguments": {"path": "a.py"},
                    }
                }],
            },
            "prompt_eval_count": 123,
            "eval_count": 7,
        }
        captured = {}

        class FakeResponse:
            def read(self):
                return json.dumps(native_payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        with mock.patch.object(agent, "resolve_context_limit", return_value=8192), \
                mock.patch.object(agent.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = agent.api_request([{"role": "user", "content": "hi"}])

        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(captured["body"]["options"]["num_ctx"], 8192)
        self.assertEqual(captured["body"]["options"]["num_predict"], 8192)
        self.assertFalse(captured["body"]["stream"])
        self.assertIn("tools", captured["body"])
        message = result["choices"][0]["message"]
        self.assertEqual(len(message["tool_calls"]), 1)
        arguments = message["tool_calls"][0]["function"]["arguments"]
        self.assertIsInstance(arguments, str)
        self.assertEqual(json.loads(arguments), {"path": "a.py"})
        self.assertEqual(result["usage"]["prompt_tokens"], 123)
        self.assertEqual(result["usage"]["total_tokens"], 130)


class SanitizeOllamaHistoryTests(unittest.TestCase):
    def test_content_list_is_joined_to_text(self):
        history = [
            {"role": "assistant", "content": [
                {"type": "thinking", "text": "hidden reasoning"},
                {"type": "text", "text": "visible answer"},
            ]},
        ]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(sanitized[0]["content"], "visible answer")

    def test_content_none_becomes_empty_string(self):
        history = [
            {"role": "assistant", "content": None},
        ]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(sanitized[0]["content"], "")

    def test_content_dict_becomes_string(self):
        history = [
            {"role": "assistant", "content": {"extra": "data"}},
        ]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(sanitized[0]["content"], "{'extra': 'data'}")

    def test_tool_call_arguments_dict_preserved_and_string_parsed(self):
        history = [
            {
                "role": "assistant",
                "content": "thinking",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": {"path": "a.py"}},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "b.py"}'},
                    },
                ],
            },
        ]
        sanitized = _sanitize_ollama_history(history)
        call1 = sanitized[0]["tool_calls"][0]
        call2 = sanitized[0]["tool_calls"][1]
        self.assertEqual(call1["function"]["arguments"], {"path": "a.py"})
        self.assertEqual(call2["function"]["arguments"], {"path": "b.py"})
        self.assertIsInstance(call1["id"], str)
        self.assertIsInstance(call1["type"], str)

    def test_tool_call_arguments_none_becomes_empty_dict(self):
        history = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": None},
                }],
            },
        ]
        sanitized = _sanitize_ollama_history(history)
        arguments = sanitized[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(arguments, {})

    def test_engine_sanitize_ollama_history_converts_string_arguments_to_dict(self):
        from modules.engine import agent_runtime as engine

        history = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "list_files", "arguments": '{"path": "."}'},
                }],
            }
        ]
        sanitized = engine.sanitize_ollama_history(history)
        self.assertEqual(sanitized[0]["content"], "")
        self.assertEqual(sanitized[0]["tool_calls"][0]["function"]["arguments"], {"path": "."})

    def test_assistant_message_with_tool_calls_is_kept(self):
        history = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}",},
                }],
            },
        ]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(len(sanitized), 1)
        self.assertEqual(sanitized[0]["role"], "assistant")
        self.assertEqual(sanitized[0]["content"], "")

    def test_tool_result_tool_call_id_becomes_string(self):
        history = [
            {"role": "tool", "tool_call_id": 12345, "content": "result"},
        ]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(sanitized[0]["tool_call_id"], "12345")

    def test_non_dict_items_are_skipped(self):
        history = ["not a dict", None, {"role": "user", "content": "hi"}]
        sanitized = _sanitize_ollama_history(history)
        self.assertEqual(len(sanitized), 1)
        self.assertEqual(sanitized[0]["content"], "hi")

    def test_original_history_not_mutated(self):
        history = [
            {"role": "assistant", "content": [
                {"type": "thinking", "text": "hidden"},
                {"type": "text", "text": "visible"},
            ]},
        ]
        original_content = history[0]["content"]
        _sanitize_ollama_history(history)
        self.assertIs(history[0]["content"], original_content)
        self.assertEqual(len(history[0]["content"]), 2)


if __name__ == "__main__":
    unittest.main()
