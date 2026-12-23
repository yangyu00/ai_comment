"""统一日志配置：格式与级别（离线）。"""

from __future__ import annotations

import logging
import unittest

from ai_comment.runtime.logging_conf import configure_logging


class LoggingConfTest(unittest.TestCase):
    def test_format_and_level(self):
        configure_logging("DEBUG")
        root = logging.getLogger()
        self.assertEqual(root.level, logging.DEBUG)
        handler = root.handlers[0]
        self.assertIn("%(asctime)s", handler.formatter._fmt)
        self.assertIn("[%(name)s]", handler.formatter._fmt)
        self.assertEqual(handler.formatter.datefmt, "%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    unittest.main(verbosity=2)
