import os
import socket
import unittest
from unittest import mock

from config.settings import Settings
from core.errors import LLMError
from intelligence import llm_client as lc
from intelligence.llm_client import (
    AnthropicClient, ChatMessage, OllamaClient, OpenAIClient, create_llm_client,
)
from tests.fake_llm_server import FakeLLMServer, anthropic_msg, ollama_chat, openai_chat

SECRET = "sk-test-SECRET-key-123456"
IMG = ("image/png", "QUJD")


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.server = FakeLLMServer().start()
        self.addCleanup(self.server.stop)

    def fast(self, client):
        client._sleep = lambda s: self.slept.append(s)
        return client

    def make_slept(self):
        self.slept = []


class OllamaTests(ServerCase):
    def client(self, **kw):
        self.make_slept()
        return self.fast(OllamaClient("llama3.1", self.server.url, **kw))

    def test_request_shape_and_response_parsing(self):
        self.server.reply("/api/chat", ollama_chat('{"ok": true}'))
        c = self.client(num_ctx=4096, max_tokens=300, temperature=0.2)
        r = c.complete("SYS", [ChatMessage("user", "hi", (IMG,)), ChatMessage("assistant", "yo"), ChatMessage("user", "again")])
        self.assertEqual((r.text, r.input_tokens, r.output_tokens, r.model), ('{"ok": true}', 11, 7, "llama3.1"))
        req = self.server.requests[0]["json"]
        self.assertEqual(req["model"], "llama3.1")
        self.assertIs(req["stream"], False)
        self.assertEqual(req["format"], "json")
        self.assertEqual(req["options"], {"temperature": 0.2, "num_predict": 300, "num_ctx": 4096})
        self.assertEqual([m["role"] for m in req["messages"]], ["system", "user", "assistant", "user"])
        self.assertEqual(req["messages"][0]["content"], "SYS")
        self.assertEqual(req["messages"][1]["images"], ["QUJD"])
        self.assertNotIn("images", req["messages"][2])

    def test_json_mode_can_be_disabled(self):
        self.server.reply("/api/chat", ollama_chat("plain"))
        self.client().complete("s", [ChatMessage("user", "x")], json_mode=False)
        self.assertNotIn("format", self.server.requests[0]["json"])

    def test_missing_content_is_an_error(self):
        self.server.reply("/api/chat", {"message": {}})
        with self.assertRaisesRegex(LLMError, "no message content"):
            self.client().complete("s", [ChatMessage("user", "x")])

    def test_check_lists_models_and_detects_a_missing_one(self):
        self.server.reply("/api/tags", {"models": [{"name": "llama3.1:latest"}, {"name": "qwen2.5:7b"}]})
        self.assertIn("has 'llama3.1'", self.client().check(deep=False))
        self.assertEqual(self.server.requests[0]["method"], "GET")
        missing = OllamaClient("mistral", self.server.url)
        with self.assertRaisesRegex(LLMError, "ollama pull mistral"):
            missing.check()


class CheckTests(ServerCase):
    def test_deep_check_sends_a_prompt_and_shallow_check_does_not_for_cloud_providers(self):
        self.server.reply("/v1/messages", anthropic_msg('{"ok": true}'))
        c = AnthropicClient("claude-x", self.server.url, api_key=SECRET)
        self.assertIn("configured", c.check(deep=False))
        self.assertEqual(self.server.requests, [])                    # no request, no tokens spent
        self.assertIn("claude-x answered", c.check())
        self.assertEqual(self.server.count("/v1/messages"), 1)

    def test_ollama_deep_check_tests_the_model_not_just_the_server(self):
        self.server.reply("/api/tags", {"models": [{"name": "m"}]}).reply("/api/chat", ollama_chat("{}"))
        c = OllamaClient("m", self.server.url)
        self.assertEqual(self.server.count("/api/chat"), 0)
        self.assertNotIn("answered", c.check(deep=False))
        self.assertEqual(self.server.count("/api/chat"), 0)           # shallow: listing models only
        self.assertIn("answered", c.check())
        self.assertEqual(self.server.count("/api/chat"), 1)

    def test_ollama_deep_check_fails_when_the_model_cannot_answer(self):
        self.server.reply("/api/tags", {"models": [{"name": "m"}]}).reply("/api/chat", (500, {"error": "model failed to load"}, {}))
        with self.assertRaisesRegex(LLMError, "HTTP 500"):
            OllamaClient("m", self.server.url, max_retries=0).check()


class AnthropicTests(ServerCase):
    def client(self, **kw):
        self.make_slept()
        return self.fast(AnthropicClient("claude-x", self.server.url, api_key=SECRET, **kw))

    def test_request_shape_headers_and_response(self):
        self.server.reply("/v1/messages", anthropic_msg("hello"))
        r = self.client(max_tokens=500).complete("SYS", [ChatMessage("user", "hi", (IMG,))])
        self.assertEqual((r.text, r.input_tokens, r.output_tokens), ("hello", 21, 9))
        req = self.server.requests[0]
        self.assertEqual(req["headers"]["x-api-key"], SECRET)
        self.assertEqual(req["headers"]["anthropic-version"], "2023-06-01")
        body = req["json"]
        self.assertEqual((body["model"], body["max_tokens"], body["system"]), ("claude-x", 500, "SYS"))
        blocks = body["messages"][0]["content"]
        self.assertEqual(blocks[0], {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}})
        self.assertEqual(blocks[1], {"type": "text", "text": "hi"})

    def test_multiple_text_blocks_are_joined_and_empty_is_an_error(self):
        self.server.reply("/v1/messages", {"content": [{"type": "text", "text": "a"}, {"type": "tool_use"}, {"type": "text", "text": "b"}]})
        self.assertEqual(self.client().complete("s", [ChatMessage("user", "x")]).text, "ab")
        self.server.reply("/v1/messages", {"content": [], "stop_reason": "max_tokens"})
        with self.assertRaisesRegex(LLMError, "no text"):
            self.client().complete("s", [ChatMessage("user", "x")])


class OpenAITests(ServerCase):
    def client(self, official=True, key=SECRET, **kw):
        self.make_slept()
        return self.fast(OpenAIClient("gpt-x", self.server.url, api_key=key, official=official, **kw))

    def test_request_shape_auth_and_response(self):
        self.server.reply("/chat/completions", openai_chat("hello"))
        r = self.client().complete("SYS", [ChatMessage("user", "hi", (IMG,))])
        self.assertEqual((r.text, r.input_tokens, r.output_tokens), ("hello", 31, 5))
        req = self.server.requests[0]
        self.assertEqual(req["headers"]["authorization"], f"Bearer {SECRET}")
        body = req["json"]
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["messages"][0], {"role": "system", "content": "SYS"})
        parts = body["messages"][1]["content"]
        self.assertEqual(parts[1]["image_url"]["url"], "data:image/png;base64,QUJD")

    def test_compatible_servers_get_no_response_format_and_no_auth_without_key(self):
        self.server.reply("/chat/completions", openai_chat("x"))
        self.client(official=False, key="").complete("s", [ChatMessage("user", "x")])
        req = self.server.requests[0]
        self.assertNotIn("response_format", req["json"])
        self.assertNotIn("authorization", req["headers"])

    def test_malformed_response(self):
        self.server.reply("/chat/completions", {"choices": []})
        with self.assertRaisesRegex(LLMError, "no choices"):
            self.client().complete("s", [ChatMessage("user", "x")])


class TransportTests(ServerCase):
    def client(self, **kw):
        self.make_slept()
        return self.fast(OpenAIClient("m", self.server.url, api_key=SECRET, **kw))

    def ask(self, c):
        return c.complete("s", [ChatMessage("user", "x")])

    def test_auth_errors_are_not_retried_and_never_echo_the_key(self):
        self.server.reply("/chat/completions", (401, {"error": f"bad key {SECRET}"}, {}))
        with self.assertRaises(LLMError) as ctx:
            self.ask(self.client())
        msg = str(ctx.exception)
        self.assertIn("HTTP 401", msg)
        self.assertIn("check the API key", msg)
        self.assertNotIn(SECRET, msg)
        self.assertEqual(self.server.count("/chat/completions"), 1)

    def test_rate_limit_retries_honour_retry_after_then_succeed(self):
        self.server.reply("/chat/completions", (429, {"e": 1}, {"Retry-After": "2"}), (503, {"e": 1}, {}), openai_chat("ok"))
        self.assertEqual(self.ask(self.client(max_retries=3)).text, "ok")
        self.assertEqual(self.slept, [2.0, 2.0])             # Retry-After first; then 2**1 backoff
        self.assertEqual(self.server.count("/chat/completions"), 3)

    def test_gives_up_after_bounded_retries(self):
        self.server.reply("/chat/completions", (500, {"e": 1}, {}))
        with self.assertRaisesRegex(LLMError, "HTTP 500"):
            self.ask(self.client(max_retries=2))
        self.assertEqual(self.server.count("/chat/completions"), 3)

    def test_retry_delay_is_capped(self):
        self.server.reply("/chat/completions", (429, {}, {"Retry-After": "9999"}), openai_chat("ok"))
        self.ask(self.client(max_retries=1))
        self.assertEqual(self.slept, [30.0])

    def test_client_errors_are_not_retried(self):
        self.server.reply("/chat/completions", (400, {"error": "bad request"}, {}))
        with self.assertRaisesRegex(LLMError, "HTTP 400"):
            self.ask(self.client())
        self.assertEqual(self.server.count("/chat/completions"), 1)

    def test_model_not_found_hint(self):
        with self.assertRaisesRegex(LLMError, "check the model name"):
            self.ask(self.client())                          # unscripted path -> 404

    def test_connection_refused_is_explained_and_fast(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        c = OllamaClient("m", f"http://127.0.0.1:{port}", max_retries=3)
        c._sleep = lambda s: self.fail("should not retry a refused connection")
        with self.assertRaisesRegex(LLMError, "connection refused \\(is it running"):
            self.ask(c)

    def test_timeout(self):
        self.server.delay = 1.5
        self.server.reply("/chat/completions", openai_chat("late"))
        c = self.client(timeout=0.3, max_retries=0)
        with self.assertRaisesRegex(LLMError, "timed out"):
            self.ask(c)

    def test_invalid_and_non_object_json(self):
        self.server.reply("/chat/completions", (200, b"<html>nope</html>", {}))
        with self.assertRaisesRegex(LLMError, "not valid JSON"):
            self.ask(self.client())
        self.server.reply("/chat/completions", (200, b"[1, 2]", {}))
        with self.assertRaisesRegex(LLMError, "unexpected response shape"):
            self.ask(self.client())

    def test_oversized_response_is_rejected(self):
        self.server.reply("/chat/completions", (200, b"{" + b" " * 500 + b"}", {}))
        with mock.patch.object(lc, "MAX_RESPONSE_BYTES", 100):
            with self.assertRaisesRegex(LLMError, "larger than"):
                self.ask(self.client())

    def test_loopback_traffic_ignores_proxy_settings(self):
        self.server.reply("/chat/completions", openai_chat("direct"))
        env = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.ask(self.client()).text, "direct")


class FactoryTests(unittest.TestCase):
    def settings(self, **kw):
        return Settings(logs_dir="/tmp/x-logs", **kw)

    def test_none_and_missing_requirements(self):
        with self.assertRaisesRegex(LLMError, "No language model"):
            create_llm_client(self.settings())
        with self.assertRaisesRegex(LLMError, "llm_model is required for ollama"):
            create_llm_client(self.settings(llm_provider="ollama"))
        with self.assertRaisesRegex(LLMError, "ANTHROPIC_API_KEY"):
            create_llm_client(self.settings(llm_provider="anthropic"))
        with self.assertRaisesRegex(LLMError, "llm_model is required for openai"):
            create_llm_client(self.settings(llm_provider="openai", api_key="k"))
        with self.assertRaisesRegex(LLMError, "OPENAI_API_KEY"):
            create_llm_client(self.settings(llm_provider="openai", llm_model="m"))

    def test_each_provider_gets_its_defaults_and_settings(self):
        o = create_llm_client(self.settings(llm_provider="ollama", llm_model="m", llm_num_ctx=4096, llm_timeout=9))
        self.assertEqual((o.provider, o.base_url, o.num_ctx, o.timeout), ("ollama", "http://localhost:11434", 4096, 9.0))
        a = create_llm_client(self.settings(llm_provider="anthropic", api_key="k"))
        self.assertEqual((a.provider, a.model, a.base_url), ("anthropic", lc.DEFAULT_ANTHROPIC_MODEL, "https://api.anthropic.com"))
        p = create_llm_client(self.settings(llm_provider="openai", llm_model="m", api_key="k"))
        self.assertEqual((p.base_url, p._official), ("https://api.openai.com/v1", True))
        local = create_llm_client(self.settings(llm_provider="openai", llm_model="m", llm_base_url="http://localhost:1234/v1"))
        self.assertFalse(local._official)                    # compatible server: no key required

    def test_api_key_is_hidden_from_repr(self):
        self.assertNotIn(SECRET, repr(self.settings(llm_provider="anthropic", api_key=SECRET)))


if __name__ == "__main__":
    unittest.main()
