import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class FirstUse(unittest.TestCase):
    def test_documented_demo_shows_chosen_words_without_using_existing_state(self):
        with tempfile.TemporaryDirectory() as temp:
            tmp = Path(temp)
            existing = tmp / "my-state"
            existing.mkdir()
            marker = existing / "affect-log.jsonl"
            marker.write_bytes(b"not part of the demo\n")
            env = dict(os.environ, QIXI_STATE=str(existing), QIXI_DIR=str(tmp/"absent"),
                       QIXI_AFFECT_CATALOG=str(tmp/"also-absent"), TMPDIR=str(tmp))
            # 记录启动解释器本身的临时项（例如 macOS 的 xcrun_db）。
            # 不预先运行栖息，也不把任何栖息产物列为例外。
            for interpreter in (sys.executable, "python3"):
                subprocess.run([interpreter, "-B", "-c", "pass"], env=env, cwd=temp,
                               check=True, capture_output=True, timeout=10)
            baseline = set(tmp.iterdir())
            result = subprocess.run([sys.executable, "-B", str(ROOT/"examples/try_reminder.py"),
                                     "--word", "轻盈", "--message", "还是这个感觉吗？"],
                                    capture_output=True, text=True, env=env, cwd=temp, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('记录的前景："轻盈"', result.stdout)
            self.assertIn("还是这个感觉吗？", result.stdout)
            self.assertIn("没有重复便条", result.stdout)
            self.assertIn("off：", result.stdout)
            self.assertEqual(set(tmp.iterdir()), baseline)
            self.assertEqual(list(existing.iterdir()), [marker])
            self.assertEqual(marker.read_bytes(), b"not part of the demo\n")

    def test_zero_interval_points_to_demo_without_creating_state(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "never-created"
            result = subprocess.run([str(ROOT/"run-qixi"), "reminder", "--state", str(state), "bind",
                                     "demo", "--min-hours", "0", "--max-hours", "0"],
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn("1–168", result.stderr)
            self.assertIn("examples/try_reminder.py", result.stderr)
            self.assertFalse(state.exists())
