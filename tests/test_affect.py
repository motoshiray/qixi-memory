"""感情这一部分（实验性）。状态记录放临时目录；词典和卡都是虚构的。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from qixi.affect import AffectError, AffectLog  # noqa: E402
from qixi.library import load_library  # noqa: E402

EXAMPLES = os.path.join(REPO, "examples", "cards")
CATALOG = os.path.join(REPO, "examples", "affect.catalog.example.json")


class Affect(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="qixi-affect-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.log = AffectLog(os.path.join(self.directory, "state"), CATALOG)
        self.library = load_library(EXAMPLES)

    def test_report_needs_something_but_declining_counts(self):
        with self.assertRaises(AffectError):
            self.log.report([])
        self.assertTrue(self.log.report(declined=True).startswith("r"))
        self.assertTrue(self.log.report(note="说不上来").startswith("r"))
        with self.assertRaises(AffectError):
            self.log.report([{"word": "稳", "layer": "表层"}])

    def test_catalog_opens_only_after_speaking_first(self):
        with self.assertRaises(AffectError):
            self.log.open_catalog("r0-000000")
        first = self.log.report([{"word": "心里沉下来了"}], now=1000)
        second = self.log.report([{"word": "想伸手"}], now=2000)
        with self.assertRaises(AffectError):                 # 不是最新的一条
            self.log.open_catalog(first, now=2001)
        with self.assertRaises(AffectError):                 # 过了一小时
            self.log.open_catalog(second, now=2000 + 3601)
        text = self.log.open_catalog(second, now=2001)
        self.assertIn("字典，不是菜单", text)
        self.assertIn("a05｜手痒", text)
        self.log.link(second, 0, "a05")
        with self.assertRaises(AffectError):                 # 对过词了
            self.log.open_catalog(second, now=2002)

    def test_link_validates_and_free_is_a_real_answer(self):
        report = self.log.report([{"word": "想伸手"}])
        with self.assertRaises(AffectError):
            self.log.link(report, 0, "a99")
        with self.assertRaises(AffectError):
            self.log.link(report, 3, "a05")
        with self.assertRaises(AffectError):
            self.log.link(report)
        with self.assertRaises(AffectError):
            self.log.link("r0-nope", 0, "a05")
        self.assertIn("认不上，留着原话", self.log.link(report, 0, recognition="free"))

    def test_log_is_append_only_and_private(self):
        report = self.log.report([{"word": "稳"}])
        with open(self.log.path, encoding="utf-8") as handle:
            before = handle.read()
        self.log.link(report, 0, "a03", card=5)
        self.log.report([{"word": "又不稳了"}])
        with open(self.log.path, encoding="utf-8") as handle:
            after = handle.read()
        self.assertTrue(after.startswith(before))
        self.assertEqual(os.stat(self.log.path).st_mode & 0o777, 0o600)

    def test_recall_finds_cards_from_the_same_state(self):
        old = self.log.report([{"word": "心里沉下来了"}], now=1000)
        self.log.link(old, 0, "a03", card=1)
        other = self.log.report([{"word": "看不清"}], now=2000)
        self.log.link(other, 0, "a04", card=8)
        now = self.log.report([{"word": "被托付了"}], now=3000)
        self.assertIn("没有在同一种状态下连过卡", self.log.recall(self.library, now))
        self.log.link(now, 0, "a03")
        text = self.log.recall(self.library)
        self.assertIn("#1｜", text)
        self.assertIn("词典「压舱」", text)
        self.assertNotIn("#8｜", text)
        self.assertIn("不是「所以现在该想起它」", text)

    def test_recall_counts_only_recognized_or_identical_words(self):
        old = self.log.report([{"word": "稳"}], now=1000)
        self.log.link(old, 0, "a03", recognition="uncertain", card=1)
        now = self.log.report([{"word": "踏实"}], now=2000)
        self.log.link(now, 0, "a03")
        self.assertIn("没有在同一种状态下连过卡", self.log.recall(self.library))
        same = self.log.report([{"word": "稳"}], now=3000)
        self.assertIn("原话「稳」", self.log.recall(self.library, same))

    def test_recall_respects_hold_and_sensitivity(self):
        old = self.log.report([{"word": "稳"}], now=1000)
        self.log.link(old, card=10)
        self.log.link(old, card=7)
        self.log.report([{"word": "稳"}], now=2000)
        text = self.log.recall(self.library)
        self.assertNotIn("#10", text)
        self.assertIn("#7｜", text)
        self.assertNotIn("借给老同事", text)

    def test_bad_catalog_is_refused(self):
        path = os.path.join(self.directory, "c.json")
        for bad in ({"a": 1}, [{"id": "x"}], [{"id": "x", "name": "甲"}, {"id": "x", "name": "乙"}]):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(bad, handle, ensure_ascii=False)
            with self.assertRaises(AffectError):
                AffectLog(self.directory, path)


class AffectOverMcp(unittest.TestCase):
    def call(self, messages, *flags):
        directory = tempfile.mkdtemp(prefix="qixi-affect-mcp-")
        self.addCleanup(shutil.rmtree, directory, True)
        environment = dict(os.environ, PYTHONPATH=REPO, QIXI_STATE=os.path.join(directory, "state"),
                           QIXI_CACHE=os.path.join(directory, "unused-cache"))
        done = subprocess.run(
            [sys.executable, "-B", "-m", "qixi", "--cards", EXAMPLES, "--no-vector", "mcp", *flags],
            input="".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages),
            capture_output=True, text=True, encoding="utf-8", env=environment, timeout=30, cwd=REPO)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines()]

    def test_tools_are_off_unless_asked_for(self):
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        report = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "state_report", "arguments": {"words": [{"word": "稳"}]}}}
        off = self.call([listing, report])
        self.assertEqual(len(off[0]["result"]["tools"]), 3)
        self.assertEqual(off[1]["error"]["code"], -32602)
        on = self.call([listing, report, dict(report, id=3, params={"name": "state_catalog", "arguments": {
            "for_report_id": "r0-nope"}})], "--affect", "--affect-catalog", CATALOG)
        self.assertEqual([tool["name"] for tool in on[0]["result"]["tools"]][3:],
                         ["state_report", "state_catalog", "state_link", "state_recall"])
        self.assertIn("report_id: r", on[1]["result"]["content"][0]["text"])
        self.assertTrue(on[2]["result"]["isError"])


class Replay(unittest.TestCase):
    def test_replay_classifies_and_respects_the_time_cutoff(self):
        import io
        sys.path.insert(0, os.path.join(REPO, "eval"))
        import replay
        from qixi import recall
        with open(os.path.join(REPO, "eval", "questions.example.jsonl"), encoding="utf-8") as handle:
            questions = [json.loads(line) for line in handle if line.strip()]
        out = io.StringIO()
        counts = replay.replay(EXAMPLES, questions, recall.RecallConfig(), out=out)
        self.assertEqual(sum(counts.values()), len(questions))
        self.assertEqual((counts["误递"], counts["递错了卡"]), (0, 0))
        lines = out.getvalue().splitlines()
        self.assertIn("递对  递 [9]", lines[2])            # 卡写成之后问
        self.assertIn("正确地没递", lines[3])              # 同一句话，卡还不存在的时候问
        self.assertEqual(replay.classify({1}, {2}), "递错了卡")
        self.assertEqual(replay.classify(set(), {2}), "误递")


if __name__ == "__main__":
    unittest.main()
