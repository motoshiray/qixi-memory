"""卡库：一个目录里的全部卡。

卡目录就是唯一的真源。这里不建磁盘索引、不留缓存：每次用之前看一眼文件有没有变，
变了就整个重读。几千张卡的量级，重读是几十毫秒的事，换来的是「不会查到旧的」。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .card import Card, Problem, parse_card


@dataclass
class Library:
    root: str
    cards: Dict[int, Card] = field(default_factory=dict)
    problems: List[Problem] = field(default_factory=list)
    files_seen: int = 0
    signature: Tuple = ()

    @property
    def errors(self) -> List[Problem]:
        return [problem for problem in self.problems if problem.level == "error"]

    @property
    def warnings(self) -> List[Problem]:
        return [problem for problem in self.problems if problem.level == "warn"]

    def readable(self) -> List[Card]:
        """没被扣住的卡，按编号排。"""
        return [card for _, card in sorted(self.cards.items()) if not card.hold]

    def held_count(self) -> int:
        return sum(1 for card in self.cards.values() if card.hold)


def card_files(root: str) -> List[str]:
    """目录下所有 .md，跳过以点开头的目录和文件，不跟符号链接。"""
    found: List[str] = []
    for current, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(name for name in directories if not name.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            full = os.path.join(current, name)
            if os.path.islink(full):
                continue
            found.append(full)
    return found


def directory_signature(root: str) -> Tuple:
    entries = []
    for path in card_files(root):
        try:
            status = os.stat(path)
        except OSError:
            continue
        entries.append((path, status.st_mtime_ns, status.st_size))
    return tuple(entries)


def load_library(root: str) -> Library:
    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(root):
        raise FileNotFoundError(f"卡目录不存在：{root}")
    library = Library(root=root, signature=directory_signature(root))
    first_path: Dict[int, str] = {}
    duplicated = set()
    for path in card_files(root):
        library.files_seen += 1
        relative = os.path.relpath(path, root)
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            library.problems.append(Problem("error", relative, f"读不了：{type(exc).__name__}"))
            continue
        card, problems = parse_card(text, relative)
        library.problems.extend(problems)
        if card is None:
            continue
        if card.id in first_path:
            # 编号撞了：两张都不收。收哪张都是在替作者做决定。
            duplicated.add(card.id)
            library.problems.append(Problem(
                "error", relative, f"编号 {card.id} 和 {first_path[card.id]} 重复，两张都没有收"))
            continue
        first_path[card.id] = relative
        library.cards[card.id] = card
    for card_id in duplicated:
        library.cards.pop(card_id, None)
    return library


class LiveLibrary:
    """用之前检查目录有没有变，变了就重读。"""

    def __init__(self, root: str):
        self.root = os.path.abspath(os.path.expanduser(root))
        self._library = load_library(self.root)

    def get(self) -> Library:
        if directory_signature(self.root) != self._library.signature:
            self._library = load_library(self.root)
        return self._library
