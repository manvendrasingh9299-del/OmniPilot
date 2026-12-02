import tempfile
import unittest
from pathlib import Path

from config.settings import PROJECT_ROOT, Settings
from core.errors import ConfigError


class SettingsTests(unittest.TestCase):
    def load(self, yaml_text=None, env=None, dotenv=None):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        cfg = None
        if yaml_text is not None:
            cfg = tmp / "c.yaml"
            cfg.write_text(yaml_text)
        denv = tmp / ".env"
        if dotenv is not None:
            denv.write_text(dotenv)
        return Settings.load(cfg, env=env or {}, dotenv_path=denv)

    def test_shipped_defaults_load(self):
        s = Settings.load(env={}, dotenv_path="/nonexistent")
        self.assertEqual((s.backend, s.screenshot_after, s.failsafe), ("auto", "on_error", True))
        self.assertEqual(s.audit_log_path, PROJECT_ROOT / "logs" / "audit.jsonl")
        self.assertEqual(s.allowed_apps, [])

    def test_precedence_yaml_then_dotenv_then_env(self):
        s = self.load("action_delay: 1.0\nmove_duration: 1.0\ntype_interval: 1.0\n",
                      env={"OPERATOR_TYPE_INTERVAL": "3"},
                      dotenv="OPERATOR_MOVE_DURATION=2\nOPERATOR_TYPE_INTERVAL=9\n# comment\n")
        self.assertEqual((s.action_delay, s.move_duration, s.type_interval), (1.0, 2.0, 3.0))

    def test_env_list_and_bool_and_hotkey_parsing(self):
        s = self.load("", env={"OPERATOR_ALLOWED_APPS": "Safari, Notes", "OPERATOR_FAILSAFE": "off",
                               "OPERATOR_EXTRA_DESTRUCTIVE_HOTKEYS": "ctrl+shift+p;alt+f4"})
        self.assertEqual(s.allowed_apps, ["Safari", "Notes"])
        self.assertIs(s.failsafe, False)
        self.assertEqual(s.extra_destructive_hotkeys, [["ctrl", "shift", "p"], ["alt", "f4"]])

    def test_invalid_values_rejected(self):
        for kwargs in [dict(yaml_text="backend: nope\n"), dict(yaml_text="screenshot_after: sometimes\n"),
                       dict(yaml_text="action_delay: -1\n"), dict(yaml_text="bogus_key: 1\n"),
                       dict(yaml_text="- a list\n"), dict(yaml_text="", env={"OPERATOR_FAILSAFE": "maybe"}),
                       dict(yaml_text="", env={"OPERATOR_ACTION_DELAY": "fast"})]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ConfigError):
                self.load(**kwargs)

    def test_phase2_settings(self):
        s = self.load("", env={"OPERATOR_OCR_ENGINE": "tesseract", "OPERATOR_OCR_LANGUAGE": "eng+deu",
                               "OPERATOR_OCR_MIN_CONFIDENCE": "55", "OPERATOR_TEXT_MATCH_THRESHOLD": "0.9",
                               "OPERATOR_USE_ACCESSIBILITY": "true"})
        self.assertEqual((s.ocr_engine, s.ocr_language, s.ocr_min_confidence, s.text_match_threshold, s.use_accessibility),
                         ("tesseract", "eng+deu", 55.0, 0.9, True))

    def test_accessibility_is_off_by_default_until_verified_on_a_mac(self):
        self.assertFalse(Settings.load(env={}, dotenv_path="/nonexistent").use_accessibility)

    def test_invalid_phase2_values(self):
        for yaml_text in ("ocr_engine: paddle\n", "ocr_min_confidence: 101\n", "ocr_min_confidence: -1\n",
                          "text_match_threshold: 0.3\n", "text_match_threshold: 1.5\n", "use_accessibility: maybe\n"):
            with self.subTest(yaml_text=yaml_text), self.assertRaises(ConfigError):
                self.load(yaml_text)

    def test_keyboard_timing_settings(self):
        d = Settings.load(env={}, dotenv_path="/nonexistent")
        self.assertEqual((d.key_delay, d.clipboard_restore_delay), (0.1, 0.6))
        s = self.load("", env={"OPERATOR_KEY_DELAY": "0.2", "OPERATOR_CLIPBOARD_RESTORE_DELAY": "1.5"})
        self.assertEqual((s.key_delay, s.clipboard_restore_delay), (0.2, 1.5))
        for yaml_text in ("key_delay: -0.1\n", "key_delay: 2\n", "clipboard_restore_delay: 9\n"):
            with self.subTest(yaml_text=yaml_text), self.assertRaises(ConfigError):
                self.load(yaml_text)

    def test_llm_settings_defaults_and_overrides(self):
        d = Settings.load(env={}, dotenv_path="/nonexistent")
        self.assertEqual((d.llm_provider, d.llm_model, d.llm_use_vision, d.api_key), ("none", "", False, ""))
        s = self.load("", env={"OPERATOR_LLM_PROVIDER": "ollama", "OPERATOR_LLM_MODEL": "llama3.1",
                               "OPERATOR_LLM_TIMEOUT": "30", "OPERATOR_AGENT_MAX_STEPS": "5",
                               "OPERATOR_LLM_USE_VISION": "true"})
        self.assertEqual((s.llm_provider, s.llm_model, s.llm_timeout, s.agent_max_steps, s.llm_use_vision),
                         ("ollama", "llama3.1", 30.0, 5, True))

    def test_api_key_comes_from_the_environment_for_the_chosen_provider_only(self):
        env = {"ANTHROPIC_API_KEY": "ant-key", "OPENAI_API_KEY": "oai-key"}
        self.assertEqual(self.load("", env={**env, "OPERATOR_LLM_PROVIDER": "anthropic"}).api_key, "ant-key")
        self.assertEqual(self.load("", env={**env, "OPERATOR_LLM_PROVIDER": "openai"}).api_key, "oai-key")
        self.assertEqual(self.load("", env=env).api_key, "")                      # provider none: nothing is loaded
        self.assertEqual(self.load("", env={**env, "OPERATOR_LLM_PROVIDER": "openai", "OPERATOR_LLM_API_KEY": "x"}).api_key, "x")
        self.assertEqual(self.load("", env={"OPERATOR_LLM_PROVIDER": "anthropic"}, dotenv="ANTHROPIC_API_KEY=from-dotenv\n").api_key, "from-dotenv")

    def test_api_keys_are_refused_in_yaml(self):
        with self.assertRaisesRegex(ConfigError, "never put API keys"):
            self.load("api_key: sk-123\n")

    def test_invalid_llm_values(self):
        for yaml_text in ("llm_provider: gemini\n", "llm_timeout: 0\n", "llm_timeout: 9999\n", "llm_temperature: 3\n",
                          "llm_max_retries: 9\n", "llm_max_tokens: 1\n", "llm_num_ctx: 10\n", "agent_max_steps: 0\n",
                          "agent_max_steps: 500\n", "agent_max_failures: 0\n", "agent_max_llm_calls: 0\n",
                          "agent_max_elements: 3\n", "llm_use_vision: maybe\n"):
            with self.subTest(yaml_text=yaml_text), self.assertRaises(ConfigError):
                self.load(yaml_text)

    def test_missing_explicit_config_is_an_error(self):
        with self.assertRaises(ConfigError):
            Settings.load("/nonexistent/config.yaml", env={}, dotenv_path="/nonexistent")

    def test_relative_paths_resolve_against_project_root(self):
        s = self.load("logs_dir: my_logs\n")
        self.assertEqual(s.logs_dir, PROJECT_ROOT / "my_logs")
        self.assertEqual(s.stop_file, PROJECT_ROOT / "my_logs" / "STOP")


if __name__ == "__main__":
    unittest.main()
