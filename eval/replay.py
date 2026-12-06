#!/usr/bin/env python3
"""在自己的卡库上回放自己的问句。见同目录的 README.md。

只读卡目录；不记账、不写日志；默认关向量（加 --vector 才用本机 Ollama）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qixi import recall  # noqa: E402
from qixi.card import parse_date  # noqa: E402
from qixi.library import card_files, load_library  # noqa: E402
from qixi.service import Service  # noqa: E402
from qixi.vectors import VectorSettings  # noqa: E402

KINDS = ("递对", "递错了卡", "漏递", "误递", "正确地没递")


def snapshot(cards_root: str, as_of: str, into: str) -> str:
    """把 as_of 这天之前的卡拷进一个临时目录。"""
    cutoff = parse_date(as_of)[1]
    library = load_library(cards_root)
    keep = {os.path.join(library.root, card.path) for card in library.cards.values() if card.date_start <= cutoff}
    target = os.path.join(into, as_of)
    os.makedirs(target, exist_ok=True)
    for path in card_files(library.root):
        if path in keep:
            shutil.copy2(path, os.path.join(target, os.path.relpath(path, library.root).replace(os.sep, "__")))
    return target


def classify(expect: set, delivered: set) -> str:
    if expect:
        if delivered & expect:
            return "递对"
        return "递错了卡" if delivered else "漏递"
    return "误递" if delivered else "正确地没递"


def replay(cards: str, questions: list, config: recall.RecallConfig, vector: bool = False, out=None) -> dict:
    out = out or sys.stdout
    config.mode = "on"
    counts = {kind: 0 for kind in KINDS}
    workspace = tempfile.mkdtemp(prefix="qixi-eval-")
    try:
        services = {}
        for number, question in enumerate(questions, start=1):
            as_of = str(question["as_of"])
            if as_of not in services:
                services[as_of] = Service(snapshot(cards, as_of, workspace), VectorSettings() if vector else None)
            outcome = recall.run(services[as_of], config, question["prompt"], session="", dry_run=True)
            expect = set(question.get("expect") or [])
            delivered = set(outcome.cards) if outcome.stage == "deliver" else set()
            kind = classify(expect, delivered)
            counts[kind] += 1
            where = "" if delivered else f"（停在 {outcome.stage}：{outcome.reason}）"
            print(f"{number:>3} {kind}  递 {sorted(delivered) or '—'}  该递 {sorted(expect) or '—'} {where}", file=out)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="回放问句，看自动递卡会怎么做。")
    parser.add_argument("--cards", required=True)
    parser.add_argument("--questions", required=True)
    parser.add_argument("--config", default="", help="递卡配置；mode 会被当成 on")
    parser.add_argument("--vector", action="store_true", help="用本机 Ollama 的向量（卡要先 embed 过）")
    arguments = parser.parse_args(argv)

    config = recall.load_config(arguments.config) if arguments.config else recall.RecallConfig()
    with open(arguments.questions, encoding="utf-8") as handle:
        questions = [json.loads(line) for line in handle if line.strip()]
    counts = replay(arguments.cards, questions, config, arguments.vector)
    print()
    print("　".join(f"{name} {count}" for name, count in counts.items()) + f"　共 {len(questions)} 题")
    print("这是在你给的题目上的回放，不是实际使用时的递送情况。题目少，就别把它当成比例来读。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
