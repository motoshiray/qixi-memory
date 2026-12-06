"""检索：词面（BM25）一路，向量一路（可选），按名次合并。

故意不吃的两样：
- 被扣住的卡（hold: true）不进候选，在任何检索结果里都不出现，也不会被送去算向量。
- Feel 一节不进索引、不进向量。那是 AI 自己留的话，不该变成「因为撞了词所以被翻出来」的东西。

为什么按名次合并（RRF）：BM25 分数和余弦相似度不是一把尺子，直接相加要调权重，
而且换一个卡库就得重调。只看名次就没有这个问题，向量不可用时也自然退化成纯词面。
"""
from __future__ import annotations

import datetime as _dt
import math
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .card import Card
from .library import Library
from .tokens import query_tokens, tokenize
from .vectors import dot

FIELD_WEIGHTS = (("title", 3.0), ("tags", 2.0), ("summary", 2.0), ("body", 1.0))
K1 = 1.2
B = 0.75
RRF_K = 60
POOL = 30          # 每一路取前多少名参加合并


@dataclass
class Hit:
    card: Card
    score: float = 0.0
    matched: int = 0                    # 问句里有几个词在这张卡里出现了
    asked: int = 0                      # 问句切出了几个词
    lexical_rank: Optional[int] = None  # 在词面一路排第几（没进前 POOL 名就是 None）
    vector_rank: Optional[int] = None
    cosine: Optional[float] = None

    @property
    def coverage(self) -> float:
        return self.matched / self.asked if self.asked else 0.0


def vector_text(card: Card) -> str:
    """送去算向量的文字：标题、标签、摘要。不含正文，不含 Feel。"""
    parts = [card.title]
    if card.tags:
        parts.append(" ".join(card.tags))
    parts.append(card.summary)
    return "\n".join(parts)


def in_range(card: Card, since: Optional[_dt.date], until: Optional[_dt.date]) -> bool:
    """按「有没有重叠」算：只写到月份的卡，那个月里的任何一天都算它。"""
    if since and card.date_end < since:
        return False
    if until and card.date_start > until:
        return False
    return True


class LexicalIndex:
    def __init__(self, library: Library):
        self.signature = library.signature
        self.cards: List[Card] = library.readable()
        self.frequencies: List[Dict[str, float]] = []
        self.lengths: List[float] = []
        document_count: Counter = Counter()
        for card in self.cards:
            weighted: Dict[str, float] = {}
            for name, weight in FIELD_WEIGHTS:
                value = getattr(card, name)
                text = " ".join(value) if isinstance(value, list) else value
                for token in tokenize(text):
                    weighted[token] = weighted.get(token, 0.0) + weight
            self.frequencies.append(weighted)
            self.lengths.append(sum(weighted.values()))
            document_count.update(weighted.keys())
        self.document_count = document_count
        self.average_length = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0.0

    def _idf(self, token: str) -> float:
        containing = self.document_count.get(token, 0)
        return math.log(1 + (len(self.cards) - containing + 0.5) / (containing + 0.5))

    def rank(self, query: str, since: Optional[_dt.date] = None,
             until: Optional[_dt.date] = None) -> List[Hit]:
        """所有对上至少一个词的卡，按分数从高到低。"""
        tokens = query_tokens(query)
        if not tokens or not self.cards:
            return []
        hits: List[Hit] = []
        for index, card in enumerate(self.cards):
            if not in_range(card, since, until):
                continue
            frequencies = self.frequencies[index]
            score = 0.0
            matched = 0
            for token in tokens:
                frequency = frequencies.get(token)
                if not frequency:
                    continue
                matched += 1
                norm = K1 * (1 - B + B * self.lengths[index] / (self.average_length or 1.0))
                score += self._idf(token) * frequency * (K1 + 1) / (frequency + norm)
            if matched:
                hits.append(Hit(card=card, score=score, matched=matched, asked=len(tokens)))
        hits.sort(key=lambda hit: (-hit.score, hit.card.id))
        return hits

    def search(self, query: str, k: int = 5, since: Optional[_dt.date] = None,
               until: Optional[_dt.date] = None) -> List[Hit]:
        hits = self.rank(query, since, until)[:max(1, k)]
        for position, hit in enumerate(hits, start=1):
            hit.lexical_rank = position
        return hits


def rank_by_vector(query_vector: Sequence[float], cards: Sequence[Card],
                   card_vectors: Dict[int, Sequence[float]], since: Optional[_dt.date] = None,
                   until: Optional[_dt.date] = None) -> List[Hit]:
    hits = [Hit(card=card, cosine=dot(query_vector, card_vectors[card.id]))
            for card in cards if card.id in card_vectors and in_range(card, since, until)]
    hits.sort(key=lambda hit: (-(hit.cosine or 0.0), hit.card.id))
    return hits


def fuse(lexical: Sequence[Hit], vector: Sequence[Hit], k: int) -> List[Hit]:
    """Reciprocal Rank Fusion：每一路取前 POOL 名，得分是 Σ 1/(RRF_K + 名次)。"""
    merged: Dict[int, Hit] = {}
    for position, hit in enumerate(lexical[:POOL], start=1):
        merged[hit.card.id] = Hit(card=hit.card, score=1.0 / (RRF_K + position), matched=hit.matched,
                                  asked=hit.asked, lexical_rank=position)
    asked = lexical[0].asked if lexical else 0
    for position, hit in enumerate(vector[:POOL], start=1):
        entry = merged.get(hit.card.id)
        if entry is None:
            entry = merged[hit.card.id] = Hit(card=hit.card, asked=asked)
        entry.score += 1.0 / (RRF_K + position)
        entry.vector_rank = position
        entry.cosine = hit.cosine
    ordered = sorted(merged.values(), key=lambda hit: (-hit.score, hit.card.id))
    return ordered[:max(1, k)]
