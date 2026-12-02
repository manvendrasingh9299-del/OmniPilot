import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main as cli
from config.settings import Settings
from tests.fake_llm_server import FakeLLMServer, ollama_chat, openai_chat
from tests.helpers import NEEDS_TESSERACT

PLAN = {"subtasks": [{"description": "Press a key"}, {"description": "Finish"}]}
PRESS = {"thought": "press shift", "status": "continue", "action": {"type": "press", "key": "shift"}}
DONE = {"thought": "all good", "status": "done", "action": None, "message": "Finished the task."}


def chat(*payloads):
    return [(200, ollama_chat(json.dumps(p)), {}) for p in payloads]


class CliAgentCase(unittest.TestCase):
    def setUp(self):
        self.server = FakeLLMServer().start()
        self.addCleanup(self.server.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.write_config(self.server.url)

    def write_config(self, url, provider="ollama", model="m1"):
        self.cfg = self.tmp / "cfg.yaml"
        self.cfg.write_text(
            f"logs_dir: {self.tmp}\naction_delay: 0\nmove_duration: 0\ntype_interval: 0\n"
            f"llm_provider: {provider}\nllm_model: {model}\nllm_base_url: {url}\nllm_timeout: 5\nllm_max_retries: 0\n")

    def invoke(self, *argv, env=None, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", io.StringIO(stdin)), mock.patch.dict(os.environ, env or {}):
            code = cli.main(["--config", str(self.cfg), "--backend", "mock", *argv])
        return code, out.getvalue(), err.getvalue()

    def closed_port_url(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return f"http://127.0.0.1:{s.getsockname()[1]}"


class LlmCheckTests(CliAgentCase):
    def test_check_ok_and_failure_modes(self):
        self.server.reply("/api/tags", {"models": [{"name": "m1:latest"}]})
        self.server.reply("/api/chat", ollama_chat('{"ok": true}'))
        code, out, _ = self.invoke("llm-check")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("ollama is running and has 'm1'", out)
        self.assertIn("ollama/m1 answered", out)                       # and the model really replied
        self.assertEqual(self.server.count("/api/chat"), 1)

        self.write_config(self.closed_port_url())
        code, _, err = self.invoke("llm-check")
        self.assertEqual(code, cli.EXIT_BAD_INPUT)
        self.assertIn("connection refused", err)

    def test_not_configured_and_missing_model(self):
        self.write_config("", provider="none")
        code, _, err = self.invoke("llm-check")
        self.assertEqual(code, cli.EXIT_BAD_INPUT)
        self.assertIn("No language model is configured", err)
        self.write_config(self.server.url, model='""')
        code, _, err = self.invoke("llm-check")
        self.assertIn("llm_model is required", err)

    def test_provider_and_model_flags_override_the_config(self):
        self.write_config(self.server.url, provider="none", model='""')
        self.server.reply("/api/tags", {"models": [{"name": "other-model"}]})
        self.server.reply("/api/chat", ollama_chat('{"ok": true}'))
        code, out, _ = self.invoke("--provider", "ollama", "--model", "other-model", "llm-check")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(self.server.requests[-1]["json"]["model"], "other-model")

    def test_doctor_reports_the_language_model(self):
        self.server.reply("/api/chat", ollama_chat('{"ok": true}'))
        self.server.reply("/api/tags", {"models": [{"name": "m1:latest"}]})
        code, out, _ = self.invoke("doctor")
        self.assertIn("language model: ollama is running and has 'm1'", out)
        self.assertEqual(self.server.count("/api/chat"), 0)              # doctor sends no prompt
        self.server.reply("/api/tags", {"models": [{"name": "other"}]})
        code, out, _ = self.invoke("doctor")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("ollama pull m1", out)


class PlanTests(CliAgentCase):
    def test_plan_prints_steps_and_executes_nothing(self):
        self.server.reply("/api/chat", *chat(PLAN))
        code, out, _ = self.invoke("plan", "do something", "--no-screen")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("1. [pending] Press a key", out)
        self.assertIn("nothing was executed", out)
        sent = self.server.requests[0]["json"]["messages"]
        self.assertTrue(sent[0]["content"].startswith("You plan tasks"))
        self.assertNotIn("CURRENT SCREEN", sent[1]["content"])

    @NEEDS_TESSERACT
    def test_plan_with_screen_context(self):
        self.server.reply("/api/chat", *chat(PLAN))
        code, _, _ = self.invoke("plan", "do something")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("CURRENT SCREEN", self.server.requests[0]["json"]["messages"][1]["content"])


@NEEDS_TESSERACT
class AgentCommandTests(CliAgentCase):
    def test_agent_runs_end_to_end_over_real_http(self):
        self.server.reply("/api/chat", *chat(PLAN, PRESS, DONE))
        code, out, _ = self.invoke("agent", "press shift then finish")
        self.assertEqual(code, cli.EXIT_OK, out)
        self.assertIn("Result: done: Finished the task.", out)
        self.assertIn("ok       press", out)
        self.assertIn("why: press shift", out)
        self.assertIn("1. [completed] Press a key", out)
        self.assertEqual(self.server.count("/api/chat"), 3)
        events = [json.loads(l)["event"] for l in (self.tmp / "audit.jsonl").read_text().splitlines()]
        self.assertIn("agent_finished", events)

    def test_every_request_carries_the_safety_prompt_and_the_screen_as_delimited_data(self):
        self.server.reply("/api/chat", *chat(PLAN, DONE))
        self.invoke("agent", "g")
        decision = self.server.requests[1]["json"]["messages"]
        self.assertIn("UNTRUSTED DATA", decision[0]["content"])
        self.assertIn("<screen>", decision[1]["content"])

    def test_needs_input_failed_and_unreachable_exit_codes(self):
        self.server.reply("/api/chat", *chat(PLAN, {"thought": "t", "status": "ask_user", "message": "Which account?"}))
        code, out, _ = self.invoke("agent", "g")
        self.assertEqual(code, cli.EXIT_NEEDS_INPUT)
        self.assertIn("Which account?", out)
        self.server.reply("/api/chat", *chat(PLAN, {"thought": "t", "status": "failed", "message": "cannot"}))
        self.assertEqual(self.invoke("agent", "g")[0], cli.EXIT_FAILED)
        self.write_config(self.closed_port_url())
        code, out, _ = self.invoke("agent", "g")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("Language model problem", out)

    def test_max_steps_flag(self):
        keys = [dict(PRESS, action={"type": "press", "key": k}) for k in ("shift", "ctrl", "alt", "tab")]
        self.server.reply("/api/chat", *chat(PLAN, *keys))
        code, out, _ = self.invoke("agent", "g", "--max-steps", "2")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("Result: limit", out)

    def test_refuses_to_start_while_the_emergency_stop_is_active(self):
        (self.tmp / "STOP").write_text("stop")
        code, _, err = self.invoke("agent", "g")
        self.assertEqual(code, cli.EXIT_STOPPED)
        self.assertIn("reset-stop", err)
        self.assertEqual(self.server.requests, [])               # no model call was made

    def test_a_missing_model_is_reported_before_anything_runs(self):
        self.write_config(self.server.url, model='""')
        code, _, err = self.invoke("agent", "g")
        self.assertEqual(code, cli.EXIT_BAD_INPUT)
        self.assertEqual(self.server.requests, [])


class PrivacyTests(CliAgentCase):
    def test_cloud_notice_names_the_destination_but_local_models_get_none(self):
        local = Settings(logs_dir=self.tmp, llm_provider="ollama", llm_model="m")
        cloud = Settings(logs_dir=self.tmp, llm_provider="anthropic", api_key="k", llm_use_vision=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._llm_client(local)
        self.assertNotIn("is sent to", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._llm_client(cloud)
        self.assertIn("text read from your screen and screenshots is sent to api.anthropic.com", out.getvalue())

    def test_api_key_never_appears_in_output_or_logs_but_is_sent_in_the_header(self):
        secret = "sk-CLI-SECRET-0123456789"
        self.write_config(self.server.url, provider="openai", model="gpt-x")
        self.server.reply("/chat/completions", (200, openai_chat('{"ok": true}'), {}))
        code, out, err = self.invoke("llm-check", env={"OPERATOR_LLM_API_KEY": secret})
        self.assertEqual(self.server.requests[0]["headers"]["authorization"], f"Bearer {secret}")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(self.server.requests[0]["headers"]["authorization"], f"Bearer {secret}")
        self.server.reply("/chat/completions", (401, {"error": f"invalid key {secret}"}, {}))
        code, out2, err2 = self.invoke("llm-check", env={"OPERATOR_LLM_API_KEY": secret})
        for text in (out, err, out2, err2, "".join(p.read_text() for p in self.tmp.glob("*.log*"))):
            self.assertNotIn(secret, text)
        self.assertIn("HTTP 401", err2)


if __name__ == "__main__":
    unittest.main()
