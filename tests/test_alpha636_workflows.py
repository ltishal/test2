"""Alpha 6.3.6: CI — .github/workflows/agent-review.yml и tests.yml.

С alpha 6.0.0 README агента и выпускные заметки ссылались на
`.github/workflows/agent-review.yml`, но каталога .github в дереве не было ни разу:
ни один workflow не запускался ни на push, ни на pull_request. 6.3.6 кладёт оба файла:

  tests.yml        — на каждый push и pull_request: все тесты (pytest) и сплошной
                     аудит инвариантов, офлайн, без ключей;
  agent-review.yml — на pull_request по engine/**, campaign.py, app.py: снимает
                     git diff с базой PR, гоняет tools.agent.run с --tests tests
                     (мутации по всему каталогу tests), кладёт report.json в
                     артефакты, печатает отчёт в шапку задачи и возвращает код
                     агента (0 чисто, 1 подтверждённые находки, 2 агент сломался).
                     ANTHROPIC_API_KEY — из секретов; без секрета переменная пустая,
                     и run.py сам пропускает LLM-разбор, детерминированная часть идёт.

Здесь — страховка от того, что workflow снова потеряется или разойдётся с
обещаниями README: файлы есть, YAML разбирается, триггеры и шаги на месте.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
AGENT = WORKFLOWS / "agent-review.yml"
TESTS = WORKFLOWS / "tests.yml"

try:
    import yaml
except ImportError:                      # в CI tests.yml ставит pyyaml; локально может не быть
    yaml = None


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def trigger(doc):
    # YAML 1.1 (PyYAML) читает голый ключ on: как True, YAML 1.2 — как "on".
    return doc["on"] if "on" in doc else doc[True]


def steps(doc):
    return [step for job in doc["jobs"].values() for step in job["steps"]]


class FilesTest(unittest.TestCase):
    def test_both_workflows_are_in_the_tree(self):
        self.assertTrue(AGENT.is_file(), "agent-review.yml пропал из дерева")
        self.assertTrue(TESTS.is_file(), "tests.yml пропал из дерева")

    def test_workflows_do_not_indent_with_tabs(self):
        for path in (AGENT, TESTS):
            self.assertNotIn("\t", path.read_text(encoding="utf-8"), path.name)

    @unittest.skipIf(yaml is None, "pyyaml не установлен")
    def test_workflows_parse_as_yaml_with_jobs(self):
        for path in (AGENT, TESTS):
            doc = load(path)
            self.assertIsInstance(doc, dict, path.name)
            self.assertIn("jobs", doc, path.name)
            self.assertTrue(doc["jobs"], path.name)


@unittest.skipIf(yaml is None, "pyyaml не установлен")
class AgentReviewWorkflowTest(unittest.TestCase):
    """Агент-ревьюер: когда запускается, что делает, куда кладёт отчёт."""

    @classmethod
    def setUpClass(cls):
        cls.path = AGENT
        cls.text = AGENT.read_text(encoding="utf-8")
        cls.doc = load(AGENT)
        cls.on = trigger(cls.doc)

    def test_runs_on_pull_request_that_touches_the_engine(self):
        self.assertIn("pull_request", self.on)
        paths = self.on["pull_request"]["paths"]
        self.assertIn("engine/**", paths)
        self.assertIn("campaign.py", paths)
        self.assertIn("app.py", paths)

    def test_does_not_run_on_plain_push(self):
        self.assertNotIn("push", self.on, "агент — только на pull_request, не на push")

    def test_takes_the_diff_against_the_pr_base(self):
        self.assertIn("github.event.pull_request.base.sha", self.text)
        self.assertIn("git diff", self.text)
        self.assertIn("fetch-depth: 0", self.text)

    def test_diff_is_limited_to_source_files(self):
        self.assertIn("-- engine campaign.py app.py", self.text,
                      "дифф — только исходники: тесты и сам инструмент не мутируются")

    def test_runs_the_agent_over_the_whole_tests_directory(self):
        self.assertIn("tools.agent.run", self.text)
        self.assertIn("--tests tests", self.text, "мутации — по всему каталогу tests")
        self.assertIn("--out report.json", self.text)

    def test_report_goes_to_artifacts(self):
        self.assertIn("actions/upload-artifact@v4", self.text)
        self.assertIn("report.json", self.text)
        self.assertIn("agent-report.md", self.text)

    def test_report_goes_to_the_step_summary(self):
        self.assertIn("$GITHUB_STEP_SUMMARY", self.text)

    def test_llm_key_comes_from_repository_secrets(self):
        self.assertIn("secrets.ANTHROPIC_API_KEY", self.text)
        self.assertNotIn("sk-ant", self.text, "ключ не должен лежать в файле")
        self.assertNotIn("--llm", self.text, "без ключа LLM-разбор должен пропускаться сам")

    def test_agent_exit_code_is_the_job_exit_code(self):
        self.assertIn("GITHUB_OUTPUT", self.text)
        self.assertIn('exit "$AGENT_EXIT"', self.text)

    def test_actions_are_pinned_to_major_versions(self):
        for action in ("actions/checkout@v4", "actions/setup-python@v5",
                       "actions/upload-artifact@v4"):
            self.assertIn(action, self.text)


@unittest.skipIf(yaml is None, "pyyaml не установлен")
class TestsWorkflowTest(unittest.TestCase):
    """tests.yml: все тесты на каждый push и pull_request, офлайн."""

    @classmethod
    def setUpClass(cls):
        cls.text = TESTS.read_text(encoding="utf-8")
        cls.doc = load(TESTS)
        cls.on = trigger(cls.doc)

    def test_runs_on_every_push_and_pull_request(self):
        self.assertIn("push", self.on)
        self.assertIn("pull_request", self.on)
        self.assertNotIn("paths", self.on.get("push") or {}, "фильтра путей нет — гоняем всё")

    def test_runs_the_whole_test_suite(self):
        # 6.4.6: тесты идут под coverage, порог — в .coveragerc (fail_under = 80).
        self.assertIn("-m pytest -q", self.text)
        self.assertIn("coverage run", self.text)
        self.assertIn("coverage report", self.text)

    def test_audits_invariants_across_the_engine(self):
        self.assertIn("tools.agent.invariants", self.text)
        self.assertIn("--paths engine app.py campaign.py", self.text)

    def test_needs_no_secrets(self):
        self.assertNotIn("secrets.", self.text, "тесты офлайн, без ключей")

    def test_installs_pyyaml_for_the_workflow_tests(self):
        self.assertIn("pyyaml", self.text)


if __name__ == "__main__":
    unittest.main()
