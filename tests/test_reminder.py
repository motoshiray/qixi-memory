"""栖息的便条：独立状态目录、虚构息、可控时钟，不碰宿主设置。"""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from qixi.affect import AffectLog
from qixi.cli import main
from qixi.reminder import Gate, settings


ROOT = Path(__file__).resolve().parents[1]
SESSION = "workshop-session"
TURN = {"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "prompt": "接着说吧。"}


def ack(rid, **extra):
    result = {"content": [{"type": "text", "text": "记下了。report_id: " + rid}], "isError": False}
    return dict({"session_id": SESSION, "hook_event_name": "PostToolUse",
                 "tool_name": "mcp__qixi__state_report", "tool_response": result}, **extra)


class Reminder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "state"
        self.now = 12 * 3600
        self.g = Gate(self.root, lambda: self.now, lambda lo, hi: lo, time.gmtime)
        self.cfg = settings(2, 3, 23, 7, "想记就留一句。", "qixi")
        self.log = AffectLog(str(self.root))

    def post(self, **kw):
        return self.log.report(now=self.now, **kw)

    def foreground(self, word="合榫"):
        return self.post(words=[{"word": word, "layer": "foreground"},
                                {"word": "内层词", "layer": "undercurrent"}], note="不公开的备注")

    def event(self, payload=None):
        out = []
        self.g.event(TURN if payload is None else payload, out.append)
        return "\n".join(out)

    def arm(self):
        self.g.bind(SESSION, self.cfg)
        rid = self.foreground()
        self.assertFalse(self.event(ack(rid)))
        self.assertTrue(self.g.status().startswith("armed"))
        return rid

    def test_off_is_read_only_and_old_history_cannot_arm(self):
        self.assertFalse(self.event())
        self.assertFalse(self.root.exists())
        rid = self.foreground()
        self.g.bind(SESSION, self.cfg)
        self.event(ack(rid))
        self.assertTrue(self.g.status().startswith("waiting"))
        rid = self.foreground()
        for event in (ack(rid, session_id="someone-else"), ack(rid, tool_name="status"),
                      ack(rid, agent_id="worker"), ack(rid, hook_event_name="PostToolUseFailure"),
                      ack(rid, tool_response={"content": ack(rid)["tool_response"]["content"], "isError": True}),
                      ack("r43200-000000"), dict(TURN, prompt="report_id: "+rid)):
            self.assertFalse(self.event(event))
            self.assertTrue(self.g.status().startswith("waiting"))
        self.event(ack(rid))
        self.assertTrue(self.g.status().startswith("armed"))

    def test_natural_turn_only_and_no_private_text_in_gate(self):
        self.arm()
        self.now += 7199
        self.assertFalse(self.event())
        self.now += 1
        for p in (dict(TURN, session_id="fork"), dict(TURN, agent_type="worker"),
                  dict(TURN, prompt="/status"), dict(TURN, role="assistant"),
                  dict(TURN, prompt=""), dict(TURN, prompt="notice: <cross-session-message>"),
                  dict(TURN, hook_event_name="Stop")):
            self.assertFalse(self.event(p))
        text = self.event()
        output = json.loads(text)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        self.assertIn("合榫", output["additionalContext"])
        self.assertIn("想记就留一句", text)
        for word in ("不公开的备注", "内层词"):
            self.assertNotIn(word, text)
        data = self.g.path.read_text()
        for word in ("合榫", "内层词", "不公开的备注", SESSION, TURN["prompt"]):
            self.assertNotIn(word, data)
        self.assertEqual(self.g.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.event())

    def test_quiet_hours_and_backlog_do_not_stack(self):
        self.arm()
        self.now += 3 * 86400 + 12 * 3600  # 00:00
        self.assertFalse(self.event())
        self.now += 7 * 3600
        self.assertTrue(self.event())
        self.assertFalse(self.event())
        self.now += 7200
        self.assertTrue(self.event())  # 没追着让它报，仍按独立的下一次机会

    def test_update_keeps_cadence_but_not_immediately_after_a_report(self):
        old = self.arm()
        self.now += 7150
        new = self.foreground("另一种前景")
        self.event(ack(new))
        self.event(ack(old))
        self.now += 60
        self.assertFalse(self.event())
        self.now += 300
        text = self.event()
        self.assertIn("另一种前景", text)
        self.assertNotIn("合榫", text)

    def test_decline_no_foreground_stop_and_switch(self):
        self.arm()
        for fields in ({"declined": True}, {"note": "单写备注"}, {"words": [{"word":"内层", "layer":"background"}]}):
            rid = self.post(**fields)
            self.event(ack(rid))
            self.assertTrue(self.g.status().startswith("waiting"))
            self.now += 7200
            self.assertFalse(self.event())
        rid = self.foreground("新词")
        self.event(ack(rid))
        self.g.bind("next-session", self.cfg)
        self.event(ack(rid, session_id="next-session"))
        self.assertTrue(self.g.status().startswith("waiting"))
        self.event(ack(self.foreground()))
        self.assertTrue(self.g.status().startswith("waiting"))
        raw = self.log.path
        before = Path(raw).read_bytes()
        self.g.stop()
        self.assertFalse(self.event())
        self.g.stop()
        self.assertEqual(before, Path(raw).read_bytes())

    def test_missing_new_ack_never_revives_an_older_word(self):
        self.arm()
        self.post(declined=True)  # 模拟宿主回调丢失
        self.now += 7200
        self.assertFalse(self.event())
        self.assertTrue(self.g.status().startswith("unconfirmed"))

    def test_concurrent_claim_and_bad_storage(self):
        self.arm()
        self.now += 7200
        with ThreadPoolExecutor(max_workers=5) as pool:
            rows = list(pool.map(lambda _: self.event(), range(15)))
        self.assertEqual(sum(bool(r) for r in rows), 1)
        self.g.path.write_text("{")
        self.assertFalse(self.event())

    def test_card_hook_has_priority_and_leaves_opportunity_unused(self):
        self.arm()
        self.now += 7200
        args = ["--cards", str(ROOT/"examples/cards"), "--no-vector", "hook",
                "--reminder-state", str(self.root)]
        for card_output in ('{"card":"available"}', ""):
            out = io.StringIO()
            with mock.patch("qixi.recall.hook", return_value=card_output), \
                 mock.patch("qixi.reminder.Gate", return_value=self.g), \
                 mock.patch("sys.stdin", io.StringIO(json.dumps(TURN))), mock.patch("sys.stdout", out):
                self.assertEqual(main(args), 0)
            if card_output:
                self.assertEqual(out.getvalue().strip(), card_output)
            else:
                self.assertIn("合榫", out.getvalue())

    def test_stdio_report_to_hook_and_entrypoint(self):
        cards = ROOT / "examples/cards"
        def cli(args, data="", executable="run-qixi", extra=None):
            result = subprocess.run([str(ROOT/executable), *map(str, args)], input=data, cwd=ROOT,
                                    capture_output=True, text=True, env=dict(os.environ, **(extra or {})))
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        common = ["reminder", "--state", self.root]
        self.assertIn("已绑定", cli([*common, "bind", SESSION]))
        request = {"jsonrpc":"2.0","id":1,"method":"tools/call",
                   "params":{"name":"state_report","arguments":{"words":[{"word":"耐心"}]}}}
        result = json.loads(cli(["--no-vector", "--cards", cards, "mcp", "--affect", "--state", self.root],
                                json.dumps(request)+"\n"))["result"]
        self.assertEqual(cli([*common, "hook"], json.dumps(ack("unused", tool_response=result))), "")
        self.assertIn("armed", cli([*common, "status"]))
        self.assertEqual(cli([*common, "hook"], "{"), "")
        self.assertIn("栖是记忆，息是感情", cli(["--help"]))
        self.assertEqual(cli(["validate"], extra={"QIXI_DIR":str(cards)}),
                         cli(["--cards", cards, "validate"]))
