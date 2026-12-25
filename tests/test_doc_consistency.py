"""口径一致性自检：文档、脚本、镜像与实现不能各写一份事实（离线）。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
HOWTO = ROOT / "how_to_run.txt"
DOCKERFILE = ROOT / "Dockerfile"
RUNSH = ROOT / "run.sh"
SETTINGS = ROOT / "ai_comment" / "config" / "settings.py"
FULL_ENV = ROOT / ".env.full.example"
ENV_EXAMPLE = ROOT / ".env.example"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _declared_keys() -> set[str]:
    """配置实现中实际出现的 AC_* 键全集（唯一事实源）。"""
    return set(re.findall(r"\b(AC_[A-Z_]+)\b", _text(SETTINGS)))


class DocConsistencyTest(unittest.TestCase):
    def test_declared_test_count_matches_discovered_suite(self):
        """文档若声明测试项数必须与实际一致；不声明则不再强制同步数字。

        数量是易变事实，硬化为跨文档契约会让「新增一个用例」就得改两份文档；
        键全集、单源类断言才是这里要锁的结构口径。
        """
        suite = unittest.defaultTestLoader.discover(
            start_dir=str(ROOT / "tests"), top_level_dir=str(ROOT))
        actual = suite.countTestCases()
        for path in (README, HOWTO):
            with self.subTest(doc=path.name):
                numbers = [int(n) for n in
                           re.findall(r"(\d+)\s*项(?:全离线| OK)", _text(path))]
                if numbers:
                    self.assertEqual(set(numbers), {actual},
                                     f"{path.name} 声明的测试项数与回归实际数量不符")

    def test_docs_only_mention_declared_config_keys(self):
        declared = _declared_keys()
        # 部署脚本文档会提到两个不属于配置声明表的键：日志归档路径与「不解析的端口键」
        deploy_only = {"AC_RUN_LOG", "AC_EXPOSE_PORT"}
        for path in (README, HOWTO, FULL_ENV, ENV_EXAMPLE):
            with self.subTest(doc=path.name):
                allowed = declared | (deploy_only if path == HOWTO else set())
                extra = set(re.findall(r"\b(AC_[A-Z_]+)\b", _text(path))) - allowed
                self.assertEqual(extra, set(),
                                 f"{path.name} 提到了实现不读取的配置键: {sorted(extra)}")

    def test_full_env_template_covers_declared_keys(self):
        listed = set(re.findall(r"\b(AC_[A-Z_]+)=", _text(FULL_ENV)))
        self.assertEqual(listed, _declared_keys())

    def test_runtime_and_healthcheck_are_single_sourced(self):
        docker = _text(DOCKERFILE)
        self.assertNotIn("COPY . /app", docker)
        self.assertIn("ai_comment.runtime.healthcheck", docker)
        self.assertTrue((ROOT / "ai_comment" / "runtime" / "healthcheck.py").is_file())
        self.assertTrue((ROOT / "ai_comment" / "runtime" / "status.py").is_file())
        self.assertTrue((ROOT / "ai_comment" / "runtime" / "model_quota.py").is_file())
        self.assertIn('-v "${PROJECT_ROOT}:${WORKING_DIR}"', _text(RUNSH))
        self.assertIn("AI_COMMENT_FAILURE_UNHEALTHY_THRESHOLD", _text(RUNSH))

    def test_project_root_contract_is_documented(self):
        """可安装模式与挂卷模式互斥，文档必须写明从别处启动时如何指定项目根。"""
        for path in (README, HOWTO, FULL_ENV):
            with self.subTest(doc=path.name):
                self.assertIn("AC_PROJECT_ROOT", _text(path))

    def test_automation_and_alert_assets_exist(self):
        """CI 与编排告警入口不能只在文档里承诺。"""
        self.assertTrue((ROOT / ".github" / "workflows" / "ci.yml").is_file())
        self.assertTrue((ROOT / "scripts" / "alert_status.py").is_file())
        ci = _text(ROOT / ".github" / "workflows" / "ci.yml")
        self.assertIn("unittest discover", ci)
        self.assertIn("ai_comment --check", ci)
        self.assertIn("scripts/alert_status.py", _text(HOWTO))

    def test_env_file_path_is_single_sourced(self):
        """自定义 .env 路径经 run.sh 注入，CLI 与 HEALTHCHECK 不各猜一份。"""
        runsh = _text(RUNSH)
        self.assertIn("AI_COMMENT_ENV_FILE", runsh)
        self.assertIn("-e \"AI_COMMENT_ENV_FILE=${AI_COMMENT_ENV_FILE}\"", runsh)
        source = _text(ROOT / "ai_comment" / "runtime" / "healthcheck.py")
        self.assertIn("env_file_path()", source)
        self.assertNotIn("from ai_comment.config.env import DEFAULT_ENV_PATH", source)

    def test_dependencies_are_pinned(self):
        """依赖精确锁定：升级不会静默改变异常类型判定口径。"""
        requirements = _text(ROOT / "requirements.txt").splitlines()
        active = [line.strip() for line in requirements
                  if line.strip() and not line.lstrip().startswith("#")]
        self.assertEqual(len(active), 2)
        for line in active:
            with self.subTest(line=line):
                self.assertIn("==", line)

    def test_run_sh_modes_are_listed_in_usage(self):
        usage = _text(RUNSH)
        for mode in ("schedule", "once", "check", "cli", "exec", "cleanup",
                     "test", "shell", "logs", "stop", "help"):
            with self.subTest(mode=mode):
                self.assertIn(f"{mode}", usage)


if __name__ == "__main__":
    unittest.main(verbosity=2)
