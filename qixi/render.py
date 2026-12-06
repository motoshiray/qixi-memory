"""把结果写成给人（和给模型）看的文字。输出要省：调用方的上下文很贵。"""
from __future__ import annotations

from typing import List, Optional

from .card import Card
from .library import Library
from .search import Hit

DEFAULT_BUDGET = 1500
LOW_COVERAGE = 0.3
SENSITIVE_NOTE = "（这张标了敏感，检索里不显示摘要；确实要看再按编号读）"
HELD_NOTE = "这张卡被扣住了（hold: true），不提供内容。要放开，由卡的主人改卡文件里的 hold 字段。"


def clip(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:max(0, limit - 1)] + "…"


def health_line(library: Library) -> str:
    """卡库有写坏的卡时，每次都说。不说，就等于默认「卡全在」。"""
    if not library.errors:
        return ""
    names = "、".join(sorted({problem.path for problem in library.errors})[:5])
    more = "…" if len({problem.path for problem in library.errors}) > 5 else ""
    return f"⚠ 卡库里有 {len({p.path for p in library.errors})} 个文件写坏了没有收进来：{names}{more}。跑 validate 看原因。"


def _why(hit: Hit, vector_used: bool) -> str:
    parts = []
    if hit.lexical_rank is not None:
        parts.append(f"词面第 {hit.lexical_rank}（对上 {hit.matched}/{hit.asked} 个词）")
    else:
        parts.append("词面没对上")
    if vector_used:
        if hit.vector_rank is not None:
            parts.append(f"向量第 {hit.vector_rank}（相似度 {hit.cosine:.2f}）")
        else:
            parts.append("向量没进前列")
    return "    ↳ " + "；".join(parts)


def render_hits(hits: List[Hit], library: Library, budget: int = DEFAULT_BUDGET,
                notices: Optional[List[str]] = None, vector_used: bool = False, why: bool = False) -> str:
    lines: List[str] = []
    health = health_line(library)
    if health:
        lines.append(health)
    lines.extend(notices or [])
    if not hits:
        lines.append("没找到对得上的卡。这只说明这次没对上，不等于没有这件事。")
        return "\n".join(lines)
    if not vector_used and hits[0].coverage < LOW_COVERAGE:
        lines.append("⚠ 最靠前的一张也只对上问句里不到三成的词，可能只是沾边。")
    if vector_used and not any(hit.lexical_rank is not None for hit in hits):
        lines.append("⚠ 这几张没有一张对上问句里的词，全是靠向量排上来的。向量总会给出几张，不代表真的相关。")
    per_hit = max(60, (budget - sum(len(line) for line in lines)) // len(hits) - (70 if why else 40))
    for rank, hit in enumerate(hits, start=1):
        card = hit.card
        lines.append(f"[{rank}] #{card.id}｜{card.date_text}｜{clip(card.title, 60)}")
        if card.sensitivity == "sensitive":
            lines.append(f"    {SENSITIVE_NOTE}")
        else:
            lines.append(f"    {clip(card.summary, per_hit)}")
        if why:
            lines.append(_why(hit, vector_used))
    lines.append("以上是候选，不是答案。要引用，先按编号读卡。")
    return "\n".join(lines)


def render_card(card: Card, part: str = "summary") -> str:
    if card.hold:
        return HELD_NOTE
    head = f"#{card.id}｜{card.date_text}｜{card.title}"
    meta = []
    if card.tags:
        meta.append("标签：" + "、".join(card.tags))
    if card.source:
        meta.append("出处：" + card.source)
    if card.updated:
        meta.append("最后修订：" + card.updated)
    lines = [head] + (["｜".join(meta)] if meta else [])
    lines += ["", "## 摘要", card.summary]
    if part == "full":
        if card.body:
            lines += ["", "## 正文", card.body]
        if card.revisions:
            lines += ["", "## 修订", card.revisions]
        if card.feel:
            lines += ["", "## Feel（写的那天的话，不是定论）", card.feel]
    elif card.body or card.feel or card.revisions:
        lines += ["", "（只显示了摘要。要全文，用 part=full。）"]
    return "\n".join(lines)


def render_stats(library: Library, vector_line: str = "") -> str:
    cards = library.cards.values()
    lines = [
        f"卡目录：收进 {len(library.cards)} 张（其中扣住 {library.held_count()} 张不提供内容，"
        f"敏感 {sum(1 for card in cards if card.sensitivity == 'sensitive' and not card.hold)} 张）；"
        f"看到 {library.files_seen} 个 .md 文件",
    ]
    if library.cards:
        first = min(card.date_start for card in cards)
        last = max(card.date_end for card in cards)
        lines.append(f"日期范围：{first.isoformat()} ～ {last.isoformat()}；编号 {min(library.cards)} ～ {max(library.cards)}")
    lines.append(f"写坏没收的：{len({p.path for p in library.errors})} 个文件；提醒：{len(library.warnings)} 条")
    if vector_line:
        lines.append(vector_line)
    return "\n".join(lines)


def render_problems(library: Library) -> str:
    if not library.problems:
        return f"{library.files_seen} 个文件都没问题。"
    lines = [str(problem) for problem in library.problems]
    lines.append(f"共 {len(library.errors)} 个错误、{len(library.warnings)} 条提醒；{len(library.cards)} 张卡收进来了。")
    return "\n".join(lines)
