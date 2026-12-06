"""只用虚构卡。标准库 unittest，不联网，不碰仓库外的任何目录（临时目录除外）。"""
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

from qixi.card import parse_card, parse_date  # noqa: E402
from qixi.library import load_library  # noqa: E402
from qixi.search import LexicalIndex  # noqa: E402
from qixi.service import Service  # noqa: E402
from qixi.tokens import query_tokens, tokenize  # noqa: E402

EXAMPLES = os.path.join(REPO, "examples", "cards")

GOOD = """---
id: 41
title: 试航
date: 2025-04-12
tags: [造船, 试航]
---
## 摘要
补缝之后第二次下水，没有再渗。

## 正文
绕着河口走了一圈。

## Feel
独一无二的暗号词：琥珀鲸。
"""


def write(directory, name, text):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class CardFormat(unittest.TestCase):
    def test_good_card(self):
        card, problems = parse_card(GOOD, "x.md")
        self.assertEqual(problems, [])
        self.assertEqual((card.id, card.title, card.tags), (41, "试航", ["造船", "试航"]))
        self.assertEqual(card.date_start, card.date_end)
        self.assertIn("没有再渗", card.summary)
        self.assertIn("琥珀鲸", card.feel)

    def test_date_precision(self):
        self.assertEqual([d.isoformat() for d in parse_date("2024-02")], ["2024-02-01", "2024-02-29"])
        self.assertEqual([d.isoformat() for d in parse_date("2023")], ["2023-01-01", "2023-12-31"])
        with self.assertRaises(ValueError):
            parse_date("去年春天")

    def test_errors_are_named(self):
        cases = {
            "缺必填字段 id": GOOD.replace("id: 41\n", ""),
            "缺必填字段 title": GOOD.replace("title: 试航\n", ""),
            "id 要是正整数": GOOD.replace("id: 41", "id: 四十一"),
            "日期写法不认识": GOOD.replace("2025-04-12", "4月12日"),
            "缺「摘要」一节": GOOD.replace("## 摘要\n补缝之后第二次下水，没有再渗。\n", ""),
            "hold 只能是": GOOD.replace("tags:", "hold: 也许\ntags:"),
            "sensitivity 只能是": GOOD.replace("tags:", "sensitivity: 很高\ntags:"),
            "开头没有用 --- 包住": GOOD.replace("---\n", "", 1),
            "date_end 早于 date": GOOD.replace("tags:", "date_end: 2025-04-01\ntags:"),
        }
        for expected, text in cases.items():
            card, problems = parse_card(text, "bad.md")
            self.assertIsNone(card, expected)
            self.assertTrue(any(expected in p.message for p in problems), (expected, [str(p) for p in problems]))

    def test_unknown_field_is_kept_with_warning(self):
        card, problems = parse_card(GOOD.replace("tags:", "mood: 晴\ntags:"), "x.md")
        self.assertEqual(card.extra, {"mood": "晴"})
        self.assertEqual([p.level for p in problems], ["warn"])

    def test_heading_inside_code_fence_is_not_a_section(self):
        text = GOOD.replace("绕着河口走了一圈。", "```\n## 摘要\n假的\n```\n绕着河口走了一圈。")
        card, problems = parse_card(text, "x.md")
        self.assertEqual(problems, [])
        self.assertNotIn("假的", card.summary)
        self.assertIn("假的", card.body)


class LibraryLoading(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="qixi-test-")
        self.addCleanup(shutil.rmtree, self.directory, True)

    def test_examples_are_clean(self):
        library = load_library(EXAMPLES)
        self.assertEqual([str(p) for p in library.problems], [])
        self.assertEqual(len(library.cards), 10)

    def test_broken_card_is_reported_not_swallowed(self):
        write(self.directory, "a.md", GOOD)
        write(self.directory, "b.md", "随手写的一段，不是卡")
        library = load_library(self.directory)
        self.assertEqual(list(library.cards), [41])
        self.assertEqual([p.path for p in library.errors if "---" in p.message], ["b.md"])
        service = Service(self.directory)
        self.assertIn("写坏了没有收进来：b.md", service.search("下水"))
        self.assertIn("写坏没收的：1 个文件", service.stats())

    def test_duplicate_ids_drop_both(self):
        write(self.directory, "a.md", GOOD)
        write(self.directory, "b.md", GOOD.replace("试航", "另一张"))
        library = load_library(self.directory)
        self.assertEqual(library.cards, {})
        self.assertTrue(any("编号 41" in p.message for p in library.errors))

    def test_dot_directories_and_non_markdown_are_skipped(self):
        os.mkdir(os.path.join(self.directory, ".trash"))
        write(os.path.join(self.directory, ".trash"), "a.md", GOOD)
        write(self.directory, "notes.txt", GOOD)
        self.assertEqual(load_library(self.directory).files_seen, 0)

    def test_edit_is_picked_up_without_restart(self):
        path = write(self.directory, "a.md", GOOD)
        service = Service(self.directory)
        self.assertIn("没找到", service.search("舷外机"))
        write(self.directory, "a.md", GOOD.replace("没有再渗。", "没有再渗。装上了舷外机。"))
        os.utime(path, None)
        self.assertIn("#41", service.search("舷外机"))


class Search(unittest.TestCase):
    def setUp(self):
        self.service = Service(EXAMPLES)

    def test_tokens(self):
        self.assertEqual(tokenize("旧船坞 v0.3"), ["旧船", "船坞", "v0.3"])
        self.assertEqual(query_tokens("还记得龙骨吗"), ["龙骨"])

    def test_finds_by_bigram(self):
        output = self.service.search("龙骨后来怎么样了")
        self.assertEqual(output.splitlines()[0], "（向量已关闭，这次只按词找。）")
        self.assertTrue(output.splitlines()[1].startswith("[1] #3｜"), output)
        self.assertIn("#9｜", output)

    def test_held_card_never_appears(self):
        self.assertNotIn("#10", self.service.search("没寄出的信 家事"))
        self.assertNotIn("#10", self.service.search("扣住 演示"))
        read = self.service.read(10, "full")
        self.assertIn("被扣住了", read)
        self.assertNotIn("演示", read)

    def test_sensitive_card_shows_no_summary_in_search(self):
        output = self.service.search("借给老同事")
        self.assertIn("#7｜", output)
        self.assertNotIn("舷外机", output)
        self.assertIn("舷外机", self.service.read(7))

    def test_feel_is_not_indexed_but_is_readable(self):
        # 「高兴」只出现在 5 号卡的 Feel 里。
        self.assertIn("没找到", self.service.search("高兴"))
        self.assertIn("高兴", self.service.read(5, "full"))
        self.assertNotIn("高兴", self.service.read(5))

    def test_date_filter_uses_overlap(self):
        self.assertIn("#6｜", self.service.search("台风", since="2024-08-30", until="2024-08-30"))
        self.assertIn("没找到", self.service.search("台风", since="2024-09"))
        self.assertIn("#4｜", self.service.search("刨子", since="2024-06-15", until="2024-06-20"))

    def test_low_coverage_is_flagged(self):
        output = self.service.search("去年冬天在山里迷路然后遇到了一只鹿，下水")
        self.assertIn("不到三成", output)

    def test_no_match_says_so(self):
        self.assertIn("不等于没有这件事", self.service.search("火星殖民"))
        self.assertIn("没有编号 999", self.service.read(999))

    def test_budget_bounds_output(self):
        self.assertLess(len(self.service.search("造船", k=10, budget=600)), 950)

    def test_ranking_is_deterministic(self):
        index = LexicalIndex(load_library(EXAMPLES))
        first = [hit.card.id for hit in index.search("造船", k=10)]
        self.assertEqual(first, [hit.card.id for hit in index.search("造船", k=10)])


class McpRoundTrip(unittest.TestCase):
    def call(self, messages):
        # 关掉向量，缓存指到不存在的临时位置：这条测试不许联网，也不许往家目录写东西。
        environment = dict(os.environ, PYTHONPATH=REPO, PYTHONDONTWRITEBYTECODE="1",
                           QIXI_CACHE=os.path.join(tempfile.gettempdir(), "qixi-test-unused"))
        process = subprocess.run(
            [sys.executable, "-B", "-m", "qixi", "--cards", EXAMPLES, "--no-vector", "mcp"],
            input="".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages),
            capture_output=True, text=True, encoding="utf-8", env=environment, timeout=30, cwd=REPO)
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line) for line in process.stdout.splitlines()]

    def test_protocol(self):
        replies = self.call([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "card_search", "arguments": {"query": "船叫什么名字", "k": 1}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "card_read", "arguments": {"id": 10, "part": "full"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "card_read", "arguments": {"id": 1, "part": "everything"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "write_card", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "resources/list"},
        ])
        self.assertEqual([r.get("id") for r in replies], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "qixi")
        self.assertEqual(replies[0]["result"]["serverInfo"]["title"], "栖息")
        names = [tool["name"] for tool in replies[1]["result"]["tools"]]
        self.assertEqual(names, ["card_search", "card_read", "library_stats"])
        self.assertIn("晚渡", replies[2]["result"]["content"][0]["text"])
        self.assertIn("被扣住了", replies[3]["result"]["content"][0]["text"])
        self.assertTrue(replies[4]["result"]["isError"])
        self.assertEqual(replies[5]["error"]["code"], -32602)
        self.assertEqual(replies[6]["error"]["code"], -32601)

    def test_garbage_line_does_not_kill_the_server(self):
        environment = dict(os.environ, PYTHONPATH=REPO,
                           QIXI_CACHE=os.path.join(tempfile.gettempdir(), "qixi-test-unused"))
        process = subprocess.run(
            [sys.executable, "-B", "-m", "qixi", "--cards", EXAMPLES, "--no-vector", "mcp"],
            input='这不是 JSON\n{"jsonrpc":"2.0","id":9,"method":"ping"}\n',
            capture_output=True, text=True, encoding="utf-8", env=environment, timeout=30, cwd=REPO)
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 9, "result": {}})


if __name__ == "__main__":
    unittest.main()
