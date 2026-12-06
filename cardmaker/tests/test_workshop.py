"""只用随附虚构资料和独立临时目录。"""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from cardmaker.batch import compile_batch, library, sources, template, validated
from cardmaker.exam import score
from cardmaker.workshop import checked_sheet, proof_text, seal, verify, write_bundle

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "cardmaker/examples/workshop"


class Workshop(unittest.TestCase):
    def setUp(self):
        self.src = sources([EX / "早班.txt", EX / "晚班.txt"])
        self.base = library(EX / "before")
        self.plan = json.loads((EX / "plan.reviewed.json").read_text(encoding="utf-8"))
        self.sheet = json.loads((EX / "second-read.example.json").read_text(encoding="utf-8"))

    def compile(self, plan=None):
        return compile_batch(self.plan if plan is None else plan, self.src, self.base)

    def test_semantics_not_merely_valid_markdown(self):
        output, receipt = self.compile()
        star = validated(output["card-0027.md"].decode(), "star")
        self.assertIn("撤掉「缺版」的初判", star.summary)
        self.assertIn("灰夹", star.body)
        self.assertNotIn("灰夹", star.summary)
        self.assertIn("早班.txt:1-2", star.body)
        self.assertIn("晚班.txt:1-2", star.body)
        ruler = validated(output["card-0004.md"].decode(), "ruler")
        self.assertIn("留白尺", ruler.summary)
        self.assertIn("量窄边", ruler.body)
        self.assertIn("实物比对", ruler.revisions)
        self.assertEqual(set(output), {"card-0004.md", "card-0027.md"})
        self.assertNotIn("旧簿上记过", ruler.body)
        for value in output.values():
            for excluded in ("茶滤", "未署来源"):
                self.assertNotIn(excluded, value.decode())
        self.assertEqual(receipt["reserved_through"], 27)
        self.assertEqual(len(receipt["dispositions"]), 6)
        self.assertNotIn("留白尺", self.base[0]["card-0004.md"].decode())

    def test_model_omissions_still_get_an_explicit_decision(self):
        plan = template(self.src, self.base, propose=lambda *_: [])
        self.assertTrue(plan["units"])
        for e in plan["units"]:
            self.assertEqual(e["action"], "pending")
            e.update(action="exclude", reason="这批暂不留卡")
        out, r = self.compile(plan)
        self.assertEqual(out, self.base[0])
        self.assertEqual(r["changed"], [])

    def test_refuses_lost_rows_unsafe_overlaps_and_bad_targets(self):
        for which in ("missing", "parked-inside-public", "inverted", "outside", "duplicate-key",
                      "retired-number", "unknown-parent", "negative", "stale-source", "stale-base",
                      "hold-field", "feel-field", "decision-needed", "correction-without-summary"):
            with self.subTest(which=which):
                p = copy.deepcopy(self.plan)
                units = p["units"]
                if which == "missing": units.pop()
                elif which == "parked-inside-public": units[0]["refs"].append(["晚班.txt", 7, 7])
                elif which == "inverted": units[0]["refs"][0][1:] = [2, 1]
                elif which == "outside": units[0]["refs"][0][1:] = [1, 1000]
                elif which == "duplicate-key": units[1]["key"] = units[0]["key"]
                elif which == "retired-number": units[0]["id"] = 12
                elif which == "unknown-parent": units[-1]["id"] = 100
                elif which == "negative": units[-1]["id"] = -2
                elif which == "stale-source": p["sources"]["早班.txt"] = "wrong"
                elif which == "stale-base": p["base"] = "wrong"
                elif which == "hold-field": units[0]["hold"] = False
                elif which == "feel-field": units[0]["feel"] = ""
                elif which == "decision-needed": units[2]["action"] = "pending"
                else: units[3]["summary"] = ""
                with self.assertRaises(ValueError):
                    self.compile(p)

    def test_held_sensitive_and_legacy_content(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "legacy.md"
            raw = self.base[0]["card-0004.md"].decode().replace("id: 4", "id: 4\nowner_flag: private")
            raw += "\n## Feel\n\nunchanged line\n"
            def run(text):
                f.write_bytes(text.replace("\n", "\r\n").encode())
                base = library(Path(d))
                p = copy.deepcopy(self.plan)
                p["base"] = template(self.src, base)["base"]
                return compile_batch(p, self.src, base)[0]
            with self.assertRaisesRegex(ValueError, "扣住"):
                run(raw.replace("id: 4", "id: 4\nhold: true"))
            with self.assertRaisesRegex(ValueError, "敏感度"):
                run(raw.replace("normal", "sensitive"))
            out = run(raw)
            self.assertIn(b"\r\n## Feel\r\n\r\nunchanged line\r\n", out["legacy.md"])
            self.assertIn(b"owner_flag: private\r\n", out["legacy.md"])

    def test_invalid_or_stale_second_read_is_not_approval(self):
        output, receipt = self.compile()
        proof = proof_text(self.plan, self.src, self.base, output, receipt)
        checked_sheet(self.sheet, self.plan, proof)
        for status in ("pending", "rework", "owner-decide"):
            sheet = copy.deepcopy(self.sheet)
            sheet["items"]["star"]["verdict"] = status
            with self.assertRaises(ValueError):
                checked_sheet(sheet, self.plan, proof)
        with self.assertRaises(ValueError):
            checked_sheet(self.sheet, self.plan, proof + " ")

    def test_exam_checks_grouping_not_card_numbers_or_wording(self):
        key = [
            dict(name="跨段", expect="same", points=[["早班.txt", 1], ["晚班.txt", 2]]),
            dict(name="初判与别件", expect="distinct", points=[["早班.txt", 1], ["晚班.txt", 4]]),
            dict(name="没夹闲话", expect="not_in_cards", points=[["早班.txt", 6]])]
        self.assertTrue(all(ok for _, ok in score(self.plan, key)))
        self.plan["units"][0]["refs"][1] = ["晚班.txt", 4, 4]
        self.plan["units"][0]["refs"].append(["早班.txt", 6, 6])
        self.assertFalse(any(ok for _, ok in score(self.plan, key)))

    def test_edition_is_new_and_detects_drift(self):
        output, receipt = self.compile()
        proof = proof_text(self.plan, self.src, self.base, output, receipt)
        approval = dict(seal(receipt, proof), second_read=checked_sheet(self.sheet, self.plan, proof))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "edition"
            write_bundle(root, output, receipt)
            self.assertEqual(verify(root, approval), 2)
            with self.assertRaises(FileExistsError):
                write_bundle(root, output, receipt)
            extra = root / "cards" / ".draft.json"
            extra.write_text("{}")
            with self.assertRaises(ValueError):
                verify(root, approval)
            extra.unlink()
            (root / "cards/card-0027.md").write_bytes(output["card-0027.md"]+b"\n")
            with self.assertRaisesRegex(ValueError, "指纹"):
                verify(root, approval)

    def test_cli_refuses_releasing_a_changed_plan_and_writing_into_old_library(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            args = ["--source", EX/"早班.txt", EX/"晚班.txt", "--base", EX/"before"]
            def call(cmd, *rest):
                return subprocess.run([sys.executable, "-B", "-m", "cardmaker.workshop", cmd,
                                       *map(str, args), *map(str, rest)], cwd=ROOT, text=True, capture_output=True)
            result = call("init", "--out", EX/"before/should-not-write.json")
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((EX/"before/should-not-write.json").exists())
            p, sheet = EX/"plan.reviewed.json", EX/"second-read.example.json"
            proof, ok = work/"proof.md", work/"ok.json"
            self.assertEqual(call("proof", "--plan", p, "--out", proof).returncode, 0)
            self.assertEqual(call("approve", "--plan", p, "--proof", proof, "--review-sheet", sheet,
                                  "--owner-reviewed", "--out", ok).returncode, 0)
            self.plan["units"][0]["summary"] += "另有安排。"
            changed = work/"changed.json"
            changed.write_text(json.dumps(self.plan), encoding="utf-8")
            self.assertNotEqual(call("release", "--plan", changed, "--review-sheet", sheet,
                                     "--approval", ok, "--out", work/"edition").returncode, 0)
            self.assertFalse((work/"edition").exists())
