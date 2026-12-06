"""自动递卡。只用虚构卡；账本、日志、向量缓存都放临时目录；不联网（向量用假的后端或关掉）。"""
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

from qixi import recall  # noqa: E402
from qixi.gate import GateConfig, decide  # noqa: E402
from qixi.service import Service  # noqa: E402
from qixi.vectors import VectorSettings  # noqa: E402
from test_vectors import FakeEmbedder  # noqa: E402

EXAMPLES = os.path.join(REPO, "examples", "cards")


class Gate(unittest.TestCase):
    def check(self, prompt, go, reason=None, signal=None):
        decision = decide(prompt)
        self.assertEqual(decision.go, go, (prompt, decision))
        if reason:
            self.assertEqual(decision.reason, reason, prompt)
        if signal:
            self.assertEqual(decision.signal, signal, prompt)

    def test_lets_through_talk_about_the_past(self):
        self.check("还记得我们给船起名字那次吗", True, signal="还记得")
        self.check("你之前说龙骨偏了多少", True, signal="之前")
        self.check("之前我们选漆的时候怎么定的", True, signal="之前")
        self.check("上次我们下水是哪天", True, signal="上次")
        self.check("你记得我们第一次下水吗", True, signal="记得")
        self.check("我记得你说过台风那几天的事吧？", True, signal="记得")
        self.check("Do you remember when we fixed the keel?", True, signal="remember when")

    def test_before_counts_as_a_past_word_by_default(self):
        # 「之前」默认就是普通过去词。这会放过「先后顺序」的用法：已知的误放，后面靠准入那一步挡。
        self.check("做完这一步之前我先去吃饭", True, signal="之前")
        self.check("我换工作之前你帮我改的那份简历叫什么名字？", True, signal="之前")

    def test_optional_narrowing_of_before_is_wrong_in_both_directions(self):
        # narrow_before 默认关。打开以后的两个已知的错，写成测试，免得以后以为它是好的。
        narrow = GateConfig(narrow_before=True)
        self.assertFalse(decide("做完这一步之前我先去吃饭", narrow).go)                    # 它想挡的
        self.assertFalse(decide("我换工作之前你帮我改的那份简历叫什么名字？", narrow).go)   # 错挡：这是往事
        self.assertTrue(decide("我们在 9:30 之前先把箱子搬上车。", narrow).go)              # 错放：数字不是汉字
        self.assertFalse(decide("我们在九点半之前先把箱子搬上车。", narrow).go)

    def test_remember_as_reminder_is_not_the_past(self):
        self.check("记得帮我买两盒铜钉回来", False, "not_about_the_past")
        self.check("我记得带钥匙了，放心好了", False, "not_about_the_past")
        self.assertTrue(decide("记得帮我买两盒铜钉回来", GateConfig(narrow_remember=False)).go)

    def test_other_refusals(self):
        self.check("", False, "empty")
        self.check(None, False, "empty")
        self.check("/compact 上次我们说到哪", False, "control_message")
        self.check("<task-notification>上次我们</task-notification>", False, "control_message")
        self.check("好的", False, "too_little_content")
        self.check("今天把龙骨再量一遍吧", False, "not_about_the_past")
        self.check("不要回忆了，上次我们说到哪", False, "stop_word")

    def test_quoted_and_code_do_not_count(self):
        self.check("「上次我们去过」这句话怎么翻译成英文比较好", False, "not_about_the_past")
        self.check("这段代码什么意思\n```\n# 上次我们改过这里\n```", False, "not_about_the_past")

    def test_known_miss_past_word_and_person_in_different_sentences(self):
        # 这是已知的漏放：过去词和人称被句号切到了两个句段里。写成测试，免得以后以为它是好的。
        self.check("想到好早之前的事。你在吗", False, "not_about_the_past")

    def test_word_lists_are_configurable(self):
        config = GateConfig(strong_past=("去年",), personal=("老周",), stop_words=("闭嘴",))
        self.assertTrue(decide("去年老周买的那批杉木", config).go)
        self.assertEqual(decide("闭嘴，去年老周买的那批杉木", config).reason, "stop_word")
        self.assertFalse(decide("上次我们下水是哪天", config).go)


class Recall(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="qixi-recall-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.state = recall.State(os.path.join(self.directory, "state"))
        self.fake = FakeEmbedder()

    def config(self, **overrides):
        return recall.RecallConfig(**{"mode": "on", "state_dir": self.state.directory, **overrides})

    def service(self, root=EXAMPLES, vectors=True):
        if not vectors:
            return Service(root)
        return Service(root, VectorSettings(model="fake", cache=os.path.join(self.directory, "v.json")),
                       embedder=self.fake)

    def run_once(self, prompt, session="s1", service=None, **overrides):
        return recall.run(service or self.service(), self.config(**overrides), prompt, session, self.state)

    def test_delivers_summary_only(self):
        outcome = self.run_once("还记得我们给船起名字那次吗")
        self.assertEqual((outcome.stage, outcome.cards), ("deliver", [5]))
        self.assertIn("晚渡", outcome.text)
        self.assertNotIn("青蒲", outcome.text)     # 正文
        self.assertNotIn("高兴", outcome.text)     # Feel
        self.assertTrue(outcome.text.startswith("<qixi-recall>"))

    def test_same_card_is_not_delivered_twice_in_a_session(self):
        self.assertEqual(self.run_once("你之前说龙骨偏了多少来着").cards, [3])
        again = self.run_once("你之前说龙骨偏了多少来着")
        self.assertEqual((again.stage, again.reason, again.text), ("dedupe", "all_delivered_before", ""))
        self.assertEqual(self.run_once("你之前说龙骨偏了多少来着", session="s2").cards, [3])

    def test_edited_card_is_delivered_again(self):
        root = os.path.join(self.directory, "cards")
        shutil.copytree(EXAMPLES, root)
        service = self.service(root=root, vectors=False)
        self.assertEqual(self.run_once("你之前说龙骨偏了多少来着", service=service).cards, [3])
        path = os.path.join(root, "card-0003.md")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("偏了八毫米", "偏了六毫米"))
        os.utime(path, None)
        self.assertIn("六毫米", self.run_once("你之前说龙骨偏了多少来着", service=service).text)

    def embedded(self):
        service = self.service()
        service.embed_all(out=open(os.devnull, "w"))
        return service

    def test_vector_only_candidates_are_not_delivered(self):
        outcome = self.run_once("上次我们说的那个涂料后来怎么样", service=self.embedded())
        self.assertEqual((outcome.stage, outcome.reason), ("admit", "nothing_admitted"))
        self.assertGreaterEqual(outcome.detail["rejected"]["vector_only"], 1)

    def test_hook_never_computes_card_vectors(self):
        outcome = self.run_once("还记得我们给船起名字那次吗")
        self.assertEqual(self.fake.calls, [])            # 缓存是空的：不在这一轮里现算
        self.assertIn("卡库还没有算过向量", outcome.text)
        self.assertEqual(outcome.cards, [5])

    def test_one_word_in_the_title_is_enough(self):
        outcome = self.run_once("你之前说龙骨偏了多少来着", service=self.service(vectors=False))
        self.assertEqual(outcome.cards[0], 3)
        strict = self.run_once("你之前说龙骨偏了多少来着", session="s2", service=self.service(vectors=False),
                               title_match_counts=False)
        self.assertEqual((strict.stage, strict.text), ("admit", ""))

    def test_weak_word_overlap_is_not_delivered(self):
        outcome = self.run_once("上次我们看的那部讲造船厂工人罢工的纪录片叫什么", service=self.service(vectors=False))
        self.assertEqual(outcome.text, "")
        self.assertEqual(outcome.stage, "admit")

    def test_sensitive_card_is_skipped_or_pointed_at(self):
        prompt = "你之前借给老同事的那笔钱后来怎么样了"
        outcome = self.run_once(prompt)
        self.assertNotIn(7, outcome.cards)
        self.assertNotIn("舷外机", outcome.text)
        pointer = self.run_once(prompt, session="s2", sensitive="pointer")
        self.assertIn(7, pointer.cards)
        self.assertIn("#7｜", pointer.text)
        self.assertNotIn("借给老同事", pointer.text)   # 标题也不给
        self.assertNotIn("舷外机", pointer.text)

    def test_held_card_is_never_delivered(self):
        outcome = self.run_once("还记得我们说过那封没寄出的信吗", service=self.service(vectors=False))
        self.assertNotIn(10, outcome.cards)
        self.assertNotIn("扣住", outcome.text)

    def test_max_cards_and_budget(self):
        prompt = "还记得我们造船的时候龙骨和下水那几次吗"
        self.assertLessEqual(len(self.run_once(prompt).cards), 2)
        one = self.run_once(prompt, session="s2", max_cards=1)
        self.assertEqual(len(one.cards), 1)
        tight = self.run_once(prompt, session="s3", budget_chars=90)
        self.assertLess(len(tight.text), 520)

    def test_observe_decides_but_says_nothing_and_keeps_no_ledger(self):
        outcome = self.run_once("还记得我们给船起名字那次吗", mode="observe")
        self.assertEqual((outcome.stage, outcome.text, outcome.cards), ("observe", "", [5]))
        self.assertEqual(self.state.delivered("s1"), {})
        self.assertEqual(self.state.recent()[-1]["reason"], "would_deliver")

    def test_off_does_nothing(self):
        outcome = self.run_once("还记得我们给船起名字那次吗", mode="off")
        self.assertEqual((outcome.reason, outcome.text), ("mode_off", ""))
        self.assertEqual(self.state.recent(), [])

    def test_log_records_every_stop_without_the_prompt(self):
        self.run_once("今天把龙骨再量一遍吧")
        self.run_once("还记得我们给船起名字那次吗")
        rows = self.state.recent()
        self.assertEqual([(row["stage"], row["reason"]) for row in rows],
                         [("gate", "not_about_the_past"), ("deliver", "delivered")])
        with open(self.state.log_path, encoding="utf-8") as handle:
            raw = handle.read()
        for fragment in ("龙骨", "起名字", "晚渡"):
            self.assertNotIn(fragment, raw)
        self.assertEqual(os.stat(self.state.log_path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.state.ledger_path).st_mode & 0o777, 0o600)

    def test_vector_trouble_is_passed_on_with_the_card(self):
        service = self.embedded()
        self.fake.fail = "连不上假的后端"
        outcome = self.run_once("还记得我们给船起名字那次吗", service=service)
        self.assertEqual(outcome.cards, [5])
        self.assertIn("⚠ 向量未启用：连不上假的后端", outcome.text)

    def test_broken_card_file_is_mentioned_with_the_card(self):
        root = os.path.join(self.directory, "cards")
        shutil.copytree(EXAMPLES, root)
        with open(os.path.join(root, "oops.md"), "w", encoding="utf-8") as handle:
            handle.write("不是卡")
        outcome = self.run_once("还记得我们给船起名字那次吗", service=self.service(root=root, vectors=False))
        self.assertIn("写坏了没有收进来：oops.md", outcome.text)


class Hook(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="qixi-hook-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.state = recall.State(os.path.join(self.directory, "state"))
        self.config = recall.RecallConfig(mode="on", state_dir=self.state.directory)
        self.payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                        "prompt": "还记得我们给船起名字那次吗"}

    def test_emits_additional_context(self):
        line = recall.hook(lambda: Service(EXAMPLES), self.config, self.payload, self.state)
        data = json.loads(line)["hookSpecificOutput"]
        self.assertEqual(data["hookEventName"], "UserPromptSubmit")
        self.assertIn("#5｜", data["additionalContext"])

    def test_other_events_and_quiet_turns_emit_nothing(self):
        self.assertEqual(recall.hook(lambda: Service(EXAMPLES), self.config, {"hook_event_name": "Stop"}, self.state), "")
        quiet = dict(self.payload, prompt="今天把龙骨再量一遍吧")
        self.assertEqual(recall.hook(lambda: Service(EXAMPLES), self.config, quiet, self.state), "")

    def test_failure_is_said_not_swallowed_and_never_raises(self):
        def broken():
            raise RuntimeError("卡目录炸了")
        line = recall.hook(broken, self.config, self.payload, self.state)
        self.assertIn("自动递卡出错了", json.loads(line)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual((self.state.recent()[-1]["stage"], self.state.recent()[-1]["reason"]), ("error", "RuntimeError"))
        observing = recall.RecallConfig(mode="observe", state_dir=self.state.directory)
        self.assertEqual(recall.hook(broken, observing, self.payload, self.state), "")

    def test_config_file(self):
        path = os.path.join(self.directory, "c.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"mode": "on", "max_cards": 1, "gate": {"stop_words": ["闭嘴"]}}, handle, ensure_ascii=False)
        config = recall.load_config(path)
        self.assertEqual((config.mode, config.max_cards, list(config.gate.stop_words)), ("on", 1, ["闭嘴"]))
        for bad in ({"mdoe": "on"}, {"mode": "sometimes"}, {"gate": {"stopwords": []}}, {"sensitive": "show"}):
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(bad, handle)
            with self.assertRaises(ValueError):
                recall.load_config(path)

    def run_cli(self, stdin, *extra):
        environment = dict(os.environ, PYTHONPATH=REPO, QIXI_STATE=self.state.directory,
                           QIXI_CACHE=os.path.join(self.directory, "unused-cache"))
        return subprocess.run([sys.executable, "-B", "-m", "qixi", "--cards", EXAMPLES, "--no-vector", "hook", *extra],
                              input=stdin, capture_output=True, text=True, encoding="utf-8", env=environment,
                              timeout=30, cwd=REPO)

    def test_command_line_hook(self):
        config_path = os.path.join(self.directory, "on.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump({"mode": "on"}, handle)
        done = self.run_cli(json.dumps(self.payload, ensure_ascii=False), "--config", config_path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("#5｜", json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_default_is_observe_and_prints_nothing(self):
        done = self.run_cli(json.dumps(self.payload, ensure_ascii=False))
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertEqual(self.state.recent()[-1]["reason"], "would_deliver")

    def test_bad_input_or_config_exits_zero_and_complains_on_stderr(self):
        for stdin, extra in (("这不是 JSON", ()), (json.dumps(self.payload), ("--config", "/nonexistent/x.json"))):
            done = self.run_cli(stdin, *extra)
            self.assertEqual((done.returncode, done.stdout), (0, ""))
            self.assertIn("栖息 hook:", done.stderr)


if __name__ == "__main__":
    unittest.main()
