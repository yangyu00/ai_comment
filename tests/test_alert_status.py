"""编排层状态告警：与 HEALTHCHECK 同源、按业务线输出告警（离线）。"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "alert_status", ROOT / "scripts" / "alert_status.py")
alert = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(alert)

NOW = datetime(2026, 12, 25, 12, 0, 0)


def _write(directory: Path, profile: str, **fields) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"phase": "idle", "heartbeat_at": NOW.isoformat(timespec="seconds"),
               "stale_seconds": 300, "last_result": "success",
               "consecutive_failures": 0}
    payload.update(fields)
    (directory / f".batch.{profile}.status").write_text(
        json.dumps(payload), encoding="utf-8")


class AlertStatusTest(unittest.TestCase):
    def test_all_healthy_returns_no_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            _write(out, "frontline")
            _write(out, "zhixiao")
            self.assertEqual(alert.evaluate([out], now=NOW), [])

    def test_stale_heartbeat_and_failures_are_reported_per_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            _write(out, "frontline", heartbeat_at=(NOW - timedelta(seconds=600)).isoformat())
            _write(out, "suixiao", consecutive_failures=3, last_error="boom")
            alerts = alert.evaluate([out], now=NOW)
            self.assertEqual(len(alerts), 2)
            self.assertTrue(any("frontline: 心跳已陈旧" in a for a in alerts))
            self.assertTrue(any("suixiao: 连续失败 3 次" in a for a in alerts))

    def test_missing_status_files_is_an_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(alert.evaluate([Path(tmp) / "output"], now=NOW))

    def test_explicit_root_uses_output_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fresh = datetime.now().isoformat(timespec="seconds")
            _write(root / "output", "frontline", heartbeat_at=fresh)
            self.assertEqual(alert.main(["--root", str(root)]), 0)
            _write(root / "output", "frontline", heartbeat_at=fresh,
                   consecutive_failures=2)
            self.assertEqual(alert.main(["--root", str(root)]), 1)
            self.assertEqual(alert.main(["--root", str(root), "--max-consecutive", "3"]), 0)
            self.assertEqual(alert.main(["--max-consecutive", "0"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
