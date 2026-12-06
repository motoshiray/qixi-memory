import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from cardmaker.__main__ import WINDOW, gguf_proposer, make_draft, render_review, source_data, windows
from qixi.card import parse_card


ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "cardmaker/examples"
SOURCE = EX / "印样间.txt"
ANSWER = EX / "reviewed.json"


def run(*args):
    return subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True, text=True)


class CardmakerTest(unittest.TestCase):
    def setUp(self):
        self.meta, self.lines = source_data(SOURCE)
        self.answer = json.loads(ANSWER.read_text(encoding="utf-8"))

    def test_documented_round_trip(self):
        original = SOURCE.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            draft, out = path / "draft.json", path / "out"
            cmd = [sys.executable, "-B", "-m", "cardmaker"]
            p = run(*cmd, "draft", SOURCE, "--date", "2032-04", "--out", draft)
            self.assertEqual(p.returncode, 0, p.stderr)
            generated = json.loads(draft.read_text(encoding="utf-8"))
            self.assertEqual(generated["source"], self.answer["source"])
            self.assertEqual([(e["start"], e["end"]) for e in generated["events"]], [(1, 3), (5, 6), (8, 9)])
            self.assertTrue(all(e["decision"] == "pending" and e["id"] is None for e in generated["events"]))
            self.assertNotEqual(run(*cmd, "export", SOURCE, draft, "--out", out, "--reviewed").returncode, 0)
            self.assertNotEqual(run(*cmd, "export", SOURCE, ANSWER, "--out", out).returncode, 0)
            self.assertFalse(out.exists())
            reviewed = [*cmd, "export", SOURCE, ANSWER, "--out", out, "--reviewed"]
            p = run(*reviewed)
            self.assertEqual(p.returncode, 0, p.stderr)
            expected = {f.name: f.read_bytes() for f in (EX / "expected").glob("*.md")}
            self.assertEqual(set(expected), {"card-0021.md", "card-0022.md"})
            self.assertEqual({f.name: f.read_bytes() for f in out.iterdir()}, expected)
            for f in out.iterdir():
                self.assertNotIn("hold:", f.read_text(encoding="utf-8"))
                self.assertNotIn("## Feel", f.read_text(encoding="utf-8"))
            p = run(ROOT / "run-qixi", "--cards", out, "validate")
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            self.assertNotEqual(run(*reviewed).returncode, 0)
            fresh = path / "existing"
            fresh.mkdir()
            self.assertNotEqual(run(*cmd, "export", SOURCE, ANSWER, "--out", fresh, "--reviewed").returncode, 0)
            self.assertFalse(list(fresh.iterdir()))
            self.assertNotEqual(run(*cmd, "draft", SOURCE, "--out", draft).returncode, 0)
            if os.name == "posix":
                self.assertEqual(draft.stat().st_mode & 0o077, 0)
                self.assertEqual(out.stat().st_mode & 0o077, 0)
        self.assertEqual(SOURCE.read_bytes(), original)

    def test_invalid_review_never_accepted(self):
        for key, value in (("id", 22), ("id", True), ("start", 0), ("end", 100),
                           ("start", True), ("summary", "## Feel"), ("summary", "字" * 601),
                           ("date", "2032-02-31"), ("date_end", "2031"), ("decision", "maybe"),
                           ("sensitivity", None), ("hold", True), ("feel", "无")):
            with self.subTest(key=key, value=value):
                edit = copy.deepcopy(self.answer)
                edit["events"][0][key] = value
                with self.assertRaises(ValueError):
                    render_review(edit, self.meta, self.lines)
        with self.assertRaises(ValueError):
            render_review(self.answer, dict(self.meta, sha256="changed"), self.lines)

    def test_skipping_everything_is_valid(self):
        for e in self.answer["events"]:
            e["decision"] = "skip"
        self.assertEqual(render_review(self.answer, self.meta, self.lines), {})

    def test_markdown_is_quoted_and_dates_can_be_coarse(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "demo.md"
            src.write_bytes("甲：同意试印。\r\n## Feel\r\n".encode("utf-8-sig"))
            meta, lines = source_data(src)
            review = make_draft(meta, lines, "")
            review["events"][0].update(decision="keep", sensitivity="sensitive", id=5,
                                       title="试印", date="2032", date_end="2032-04", summary="甲同意试印。")
            text = render_review(review, meta, lines)[5]
            card, problems = parse_card(text, "card-0005.md")
            self.assertFalse(problems)
            self.assertEqual(card.source, "demo.md:1-2")
            self.assertEqual(card.sensitivity, "sensitive")
            self.assertEqual(card.feel, "")
            self.assertIn("> ## Feel", card.body)

    def test_window_splits_do_not_lose_lines(self):
        lines = ["", "甲" * WINDOW, "乙", "  ", "丙", "丁", ""]
        self.assertEqual(list(windows(lines)), [(2, 2), (3, 3), (5, 6)])

    def test_model_only_suggests_within_window(self):
        def propose(lines, a, b):
            if b - a < 2:
                return []
            return [dict(start=a, end=a, title="初次试印", summary="校样员检查叶尖。"),
                    dict(start=a+1, end=b, title="再次试印", summary="隔片翻面后慢转。")]
        events = make_draft(self.meta, self.lines, "", propose)["events"]
        self.assertEqual([e["start"] for e in events], [1, 2])
        self.assertTrue(all(e["decision"] == "pending" for e in events))
        for fields in ({"decision": "keep"}, {"start": 0}, {"summary": ""}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                make_draft(self.meta, self.lines, "", lambda l, a, b: [
                    dict(dict(start=a, end=b, title="试印", summary="试印。"), **fields)])

    def test_gguf_adapter_without_model_or_network(self):
        backend = mock.Mock()
        model = backend.Llama.return_value
        reply = {"start": 1, "end": 1, "title": "试印", "summary": "留下印样。"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {"llama_cpp": backend}):
            file = Path(tmp) / "dummy.gguf"
            file.touch()
            propose = gguf_proposer(file)
            model.create_chat_completion.return_value = {"choices": [{"message": {
                "content": json.dumps({"events": [reply]})}}]}
            self.assertEqual(propose(["校样员：留下印样。"], 1, 1), [reply])
            model.create_chat_completion.return_value = {"choices": []}
            with self.assertRaises(ValueError):
                propose(["甲"], 1, 1)
