"""命令行和 MCP 共用的动作。

向量这一路的规矩：用不了就说为什么，每次都说；不悄悄退回只按词找。
"""
from __future__ import annotations

import sys
from typing import Dict, List, Optional, Sequence, Tuple

from .card import Card, parse_date
from .library import LiveLibrary
from .render import DEFAULT_BUDGET, render_card, render_hits, render_stats
from .search import LexicalIndex, fuse, rank_by_vector, vector_text
from .vectors import (BATCH, BUILD_TIMEOUT_S, QUERY_TIMEOUT_S, OllamaEmbedder, VectorCache,
                      VectorSettings, VectorUnavailable, default_cache_path, text_key)

MODES = ("hybrid", "lexical", "vector")
# 查询时顺手补算的上限。超过这个数就不在查询里算了（会卡住调用方），提醒去跑 embed。
LAZY_EMBED_LIMIT = 16
VECTOR_OFF = "向量已关闭"


class Service:
    def __init__(self, root: str, vectors: Optional[VectorSettings] = None, embedder=None):
        """vectors=None 表示关掉向量。embedder 只在测试里传（假的后端）。"""
        self.live = LiveLibrary(root)
        self.settings = vectors
        self._embedder = embedder
        self._index: Optional[LexicalIndex] = None
        self._cache: Optional[VectorCache] = None
        self._setup_problem = ""
        if vectors is not None:
            try:
                if self._embedder is None:
                    self._embedder = OllamaEmbedder(vectors.url, vectors.model)
                self._cache = VectorCache(vectors.cache or default_cache_path(self.live.root), vectors.model)
            except VectorUnavailable as exc:
                self._setup_problem = str(exc)

    # ---- 卡库和索引 -------------------------------------------------

    def _current(self):
        library = self.live.get()
        if self._index is None or self._index.signature != library.signature:
            self._index = LexicalIndex(library)
        return library, self._index

    def _keys(self, cards: Sequence[Card]) -> Dict[int, str]:
        return {card.id: text_key(vector_text(card)) for card in cards}

    def _card_vectors(self, cards: Sequence[Card]) -> Tuple[Dict[int, List[float]], List[Card]]:
        """(有向量的卡 → 向量, 还没有向量的卡)。"""
        have: Dict[int, List[float]] = {}
        missing: List[Card] = []
        for card in cards:
            vector = self._cache.get(text_key(vector_text(card))) if self._cache else None
            if vector is None:
                missing.append(card)
            else:
                have[card.id] = vector
        return have, missing

    def _embed_cards(self, cards: Sequence[Card], timeout: float, progress=None) -> None:
        for start in range(0, len(cards), BATCH):
            batch = cards[start:start + BATCH]
            vectors = self._embedder.embed([vector_text(card) for card in batch], timeout=timeout)
            for card, vector in zip(batch, vectors):
                self._cache.put(text_key(vector_text(card)), vector)
            if progress:
                progress(min(start + BATCH, len(cards)), len(cards))

    # ---- 动作 -------------------------------------------------------

    def candidates(self, query: str, k: int = 5, since: str = "", until: str = "", mode: str = "hybrid",
                   lazy_embed: bool = True, query_timeout: float = QUERY_TIMEOUT_S):
        """找卡，不排版。返回 (候选, 要说的话, 这次用没用上向量, 卡库)。"""
        if mode not in MODES:
            raise ValueError("mode 只能是 " + " / ".join(MODES))
        library, index = self._current()
        since_date = parse_date(since)[0] if since else None
        until_date = parse_date(until)[1] if until else None
        k = max(1, min(int(k), 20))
        notices: List[str] = []

        lexical = index.rank(query, since_date, until_date) if mode != "vector" else []
        vector = None
        if mode != "lexical":
            try:
                vector = self._vector_hits(query, index.cards, since_date, until_date, notices,
                                           lazy_embed=lazy_embed, query_timeout=query_timeout)
            except VectorUnavailable as exc:
                if self.settings is None:
                    notices.append("（向量已关闭，这次只按词找。）")
                else:
                    notices.append(f"⚠ 向量未启用：{exc}。这次只按词找。")
                if mode == "vector":
                    lexical = index.rank(query, since_date, until_date)
        elif self.settings is not None:
            notices.append("（这次按要求只按词找。）")

        if vector is None:
            hits = lexical[:k]
            for position, hit in enumerate(hits, start=1):
                hit.lexical_rank = position
        else:
            hits = fuse(lexical, vector, k)
        return hits, notices, vector is not None, library

    def search(self, query: str, k: int = 5, since: str = "", until: str = "",
               budget: int = DEFAULT_BUDGET, mode: str = "hybrid", why: bool = False) -> str:
        hits, notices, vector_used, library = self.candidates(query, k, since, until, mode)
        return render_hits(hits, library, budget, notices=notices, vector_used=vector_used, why=why)

    def _vector_hits(self, query, cards, since_date, until_date, notices, lazy_embed=True,
                     query_timeout=QUERY_TIMEOUT_S):
        if self.settings is None:
            raise VectorUnavailable(VECTOR_OFF)
        if self._setup_problem:
            raise VectorUnavailable(self._setup_problem)
        if self._cache.discarded_model:
            notices.append(f"⚠ 向量缓存是用另一个模型（{self._cache.discarded_model}）算的，已作废，要重算。")
        have, missing = self._card_vectors(cards)
        if missing and lazy_embed and len(missing) <= LAZY_EMBED_LIMIT:
            self._embed_cards(missing, QUERY_TIMEOUT_S)
            self._cache.save()
            have, missing = self._card_vectors(cards)
        if missing:
            notices.append(f"⚠ 有 {len(missing)} 张卡还没有向量，这些卡这次只按词找。跑一次 embed 补上。")
        if not have:
            raise VectorUnavailable("卡库还没有算过向量（先跑一次 embed）")
        query_vector = self._embedder.embed([query], timeout=query_timeout)[0]
        return rank_by_vector(query_vector, cards, have, since_date, until_date)

    def embed_all(self, out=None) -> str:
        """把还没有向量的卡都算上，并清掉已经没有对应卡的旧向量。"""
        out = out or sys.stderr
        if self.settings is None:
            return f"✗ {VECTOR_OFF}，没有可做的。"
        if self._setup_problem:
            return f"✗ {self._setup_problem}"
        library, index = self._current()
        lines: List[str] = []
        if self._cache.discarded_model:
            lines.append(f"向量缓存是用另一个模型（{self._cache.discarded_model}）算的，全部重算。")
        _, missing = self._card_vectors(index.cards)
        try:
            self._embed_cards(missing, BUILD_TIMEOUT_S,
                              progress=lambda done, total: print(f"  {done}/{total}", file=out, flush=True))
        except VectorUnavailable as exc:
            self._cache.save()   # 已经算出来的留着，下次接着算
            return f"✗ 向量没算完：{exc}"
        stale = self._cache.keep_only(self._keys(index.cards).values())
        self._cache.save()
        lines.append(f"新算 {len(missing)} 张，清掉旧向量 {stale} 条；现在 {len(index.cards)} 张可检索的卡都有向量。")
        lines.append(f"扣住的 {library.held_count()} 张没有送去算。模型：{self.settings.model}。")
        return "\n".join(lines)

    def read(self, card_id: int, part: str = "summary") -> str:
        library, _ = self._current()
        if part not in ("summary", "full"):
            raise ValueError("part 只能是 summary 或 full")
        card = library.cards.get(int(card_id))
        if card is None:
            broken = len({problem.path for problem in library.errors})
            hint = f"（卡库里有 {broken} 个文件写坏了没收进来，也可能是其中之一。）" if broken else ""
            return f"没有编号 {card_id} 的卡。{hint}"
        return render_card(card, part)

    def stats(self) -> str:
        library, index = self._current()
        if self.settings is None:
            vector_line = f"检索方式：只按词找（{VECTOR_OFF}）"
        elif self._setup_problem:
            vector_line = f"检索方式：只按词找（⚠ 向量未启用：{self._setup_problem}）"
        else:
            have, missing = self._card_vectors(index.cards)
            vector_line = (f"检索方式：按词找＋向量（模型 {self.settings.model}，"
                           f"{len(have)} 张有向量，{len(missing)} 张还没有；能不能连上要查询时才知道）")
        return render_stats(library, vector_line)
