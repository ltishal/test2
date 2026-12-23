"""Provider selection is config, and config that silently flips costs a day of debugging."""
import unittest

from engine.provider import ProviderConfigError, resolve_provider


class ProviderSelectionTest(unittest.TestCase):
    def resolve(self, **env):
        return resolve_provider({k: v for k, v in env.items() if v is not None})

    def test_openai_key_alone_selects_openai(self):
        got = self.resolve(OPENAI_API_KEY="sk-1", OPENAI_MODEL="m")
        self.assertEqual(got.name, "openai")
        self.assertEqual(got.model, "m")
        self.assertEqual(got.source, "auto")

    def test_yandex_key_alone_selects_yandex(self):
        got = self.resolve(YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f", YANDEX_MODEL="y")
        self.assertEqual(got.name, "yandex")
        self.assertEqual(got.model, "gpt://f/y")
        self.assertEqual(got.base_url, "https://ai.api.cloud.yandex.net/v1")

    def test_both_present_does_not_silently_pick_yandex(self):
        """The regression: USE_YANDEX = bool(YANDEX_API_KEY) used to win here, silently."""
        got = self.resolve(YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f",
                           OPENAI_API_KEY="sk-1", OPENAI_MODEL="new")
        self.assertEqual(got.name, "openai")
        self.assertEqual(got.model, "new")
        self.assertIn("LLM_PROVIDER=yandex", got.note)

    def test_explicit_llm_provider_beats_auto(self):
        got = self.resolve(LLM_PROVIDER="yandex", YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f",
                           OPENAI_API_KEY="sk-1")
        self.assertEqual(got.name, "yandex")
        self.assertEqual(got.source, "LLM_PROVIDER")

        got = self.resolve(LLM_PROVIDER="openai", YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f",
                           OPENAI_API_KEY="sk-1", OPENAI_MODEL="m2")
        self.assertEqual(got.name, "openai")
        self.assertEqual(got.source, "LLM_PROVIDER")

    def test_unknown_provider_value_is_rejected(self):
        with self.assertRaises(ProviderConfigError):
            self.resolve(LLM_PROVIDER="gpt5", OPENAI_API_KEY="sk-1")

    def test_missing_configuration_explains_itself(self):
        with self.assertRaises(ProviderConfigError) as ctx:
            self.resolve()
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))

    def test_yandex_without_folder_is_rejected(self):
        with self.assertRaises(ProviderConfigError):
            self.resolve(LLM_PROVIDER="yandex", YANDEX_API_KEY="ya")

    def test_local_server_needs_no_key(self):
        got = self.resolve(OPENAI_BASE_URL="http://127.0.0.1:11434/v1")
        self.assertEqual(got.name, "openai")
        self.assertEqual(got.api_key, "ollama")
        self.assertEqual(got.model, "gpt-4o-mini")

    def test_variable_names_follow_the_selected_provider(self):
        self.assertEqual(self.resolve(OPENAI_API_KEY="k").key_variable, "OPENAI_API_KEY")
        self.assertEqual(self.resolve(OPENAI_API_KEY="k").model_variable, "OPENAI_MODEL")
        ya = self.resolve(YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f")
        self.assertEqual(ya.key_variable, "YANDEX_API_KEY")
        self.assertEqual(ya.model_variable, "YANDEX_MODEL")

    def test_prefix_is_not_applied_twice(self):
        got = self.resolve(LLM_PROVIDER="yandex", YANDEX_API_KEY="ya", YANDEX_FOLDER_ID="f",
                           YANDEX_MODEL="gpt://f/already")
        self.assertEqual(got.model, "gpt://f/already")

    def test_health_fields_are_serialisable(self):
        payload = self.resolve(OPENAI_API_KEY="k").as_dict()
        self.assertEqual(payload["provider"], "OpenAI-compatible")
        self.assertEqual(payload["provider_selected_by"], "auto")
        self.assertIsNone(payload["provider_note"])


if __name__ == "__main__":
    unittest.main()
