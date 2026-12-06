"""自动递卡：用户说到往事时，把一两张卡的摘要带进这一轮。

顺序是：入口门 → 找卡 → 准入 → 去重和预算 → 递出 → 记账。每一步没过都写一行日志，写明停在哪、为什么。

几条不让步的规矩：
- 只递摘要。正文和 Feel 不递。
- 扣住的卡不递。敏感的卡默认不递。
- 纯靠向量排上来、词面一个词都没对上的卡不递。向量总会给出几张，它自己说了不算。
- 同一个会话里递过的卡不再递，除非卡的内容改过。
- 出了错不能卡住用户的这一轮，但也不能装作没事：递一行「这轮没查成」。
- 日志里不写用户的原话。
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence

from .gate import Decision, GateConfig, decide
from .render import clip, health_line
from .search import Hit, vector_text
from .service import Service
from .tokens import query_tokens, tokenize
from .vectors import text_key

MODES = ("off", "observe", "on")
SESSIONS_KEPT = 32
LOG_MAX_BYTES = 512 * 1024
HOOK_QUERY_TIMEOUT_S = 3.0
HEADER = ("（自动递来的记忆卡摘要。这是按词面和语义找到的候选，可能不是用户说的那件事；"
          "对不上就别用，用户没问到也不必提。要引用细节，先用 card_read 按编号读。）")
from . import setting

FAILURE_NOTE = "（栖息：这一轮的自动递卡出错了，没有查卡。需要翻往事请手动用 card_search。）"


@dataclass
class RecallConfig:
    mode: str = "observe"            # off 不做；observe 照常判断但不递，只记日志；on 真递
    max_cards: int = 2               # 一轮最多几张
    budget_chars: int = 1200         # 一轮递出的摘要总字数上限
    min_matched: int = 2             # 至少对上问句里几个词才递
    min_coverage: float = 0.5        # 问句切出的词太少时，改看对上的比例
    title_match_counts: bool = True  # 只对上一个词、但它在卡的标题里，也算
    pool: int = 10                   # 从前几名里挑
    sensitive: str = "skip"          # skip 不递；pointer 只递编号和日期，不递标题和摘要
    state_dir: str = ""              # 账本和日志放哪；空 = ~/.local/state/qixi
    gate: GateConfig = field(default_factory=GateConfig)


def load_config(path: str) -> RecallConfig:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("配置文件要是一个 JSON 对象")
    gate_data = data.pop("gate", {}) or {}
    known = set(RecallConfig.__dataclass_fields__) - {"gate"}
    unknown = sorted(set(data) - known) + sorted(f"gate.{key}" for key in set(gate_data) - set(GateConfig.__dataclass_fields__))
    if unknown:
        # 写错的键名如果被悄悄忽略，用户会以为自己的设置生效了。
        raise ValueError("配置里有不认识的键：" + "、".join(unknown))
    config = RecallConfig(**data, gate=GateConfig(**gate_data))
    if config.mode not in MODES:
        raise ValueError("mode 只能是 " + " / ".join(MODES))
    if config.sensitive not in ("skip", "pointer"):
        raise ValueError("sensitive 只能是 skip / pointer")
    return config


def default_state_dir() -> str:
    return setting("STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "qixi")


class State:
    """账本（每个会话递过哪些卡）和日志。都在卡目录之外。"""

    def __init__(self, directory: str):
        self.directory = directory or default_state_dir()
        self.ledger_path = os.path.join(self.directory, "ledger.json")
        self.log_path = os.path.join(self.directory, "recall-log.jsonl")

    def _ensure(self) -> None:
        os.makedirs(self.directory, mode=0o700, exist_ok=True)

    def delivered(self, session: str) -> Dict[str, str]:
        try:
            with open(self.ledger_path, encoding="utf-8") as handle:
                return dict(json.load(handle).get("sessions", {}).get(session, {}).get("cards", {}))
        except FileNotFoundError:
            return {}

    def record(self, session: str, cards: Dict[int, str]) -> None:
        self._ensure()
        descriptor = os.open(self.ledger_path, os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "r+", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            raw = handle.read()
            data = json.loads(raw) if raw.strip() else {}
            sessions = data.setdefault("sessions", {})
            entry = sessions.setdefault(session, {"cards": {}})
            entry["cards"].update({str(card_id): key for card_id, key in cards.items()})
            entry["at"] = int(time.time())
            for stale in sorted(sessions, key=lambda name: sessions[name].get("at", 0))[:-SESSIONS_KEPT]:
                del sessions[stale]
            handle.seek(0)
            handle.truncate()
            json.dump(data, handle, ensure_ascii=False)

    def log(self, **fields) -> None:
        self._ensure()
        try:
            if os.path.getsize(self.log_path) > LOG_MAX_BYTES:
                with open(self.log_path, encoding="utf-8") as handle:
                    lines = handle.readlines()
                with open(self.log_path, "w", encoding="utf-8") as handle:
                    handle.writelines(lines[len(lines) // 2:])
        except FileNotFoundError:
            pass
        descriptor = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": int(time.time()), **fields}, ensure_ascii=False) + "\n")

    def recent(self, count: int = 20) -> List[dict]:
        try:
            with open(self.log_path, encoding="utf-8") as handle:
                return [json.loads(line) for line in handle.readlines()[-count:] if line.strip()]
        except FileNotFoundError:
            return []


@dataclass
class Outcome:
    stage: str                       # 停在哪一步：gate / retrieve / admit / dedupe / deliver / observe / error
    reason: str
    text: str = ""                   # 要递进会话的文字；空就是不递
    cards: List[int] = field(default_factory=list)
    detail: Dict[str, object] = field(default_factory=dict)


def admitted(hit: Hit, query: str, config: RecallConfig) -> str:
    """能不能递。返回空串表示可以，否则是不递的原因。

    这几条线是凭经验定的，没有校准过：
    - 词面一个词都没对上的不递（纯靠向量排上来的）。
    - 对上两个以上的词，递。
    - 只对上一个词，但这个词在卡的标题里，递。标题里的词通常就是这件事的名字。
    - 问句本身切不出几个词、而对上了一半以上，递。
    """
    if hit.lexical_rank is None or not hit.matched:
        return "vector_only"
    if hit.matched >= config.min_matched:
        return ""
    if config.title_match_counts and set(query_tokens(query)) & set(tokenize(hit.card.title)):
        return ""
    if hit.asked and hit.coverage >= config.min_coverage:
        return ""
    return "too_few_words_matched"


def assemble(hits: Sequence[Hit], notices: Sequence[str], health: str, config: RecallConfig) -> str:
    lines = ["<qixi-recall>", HEADER]
    if health:
        lines.append(health)
    lines.extend(notice for notice in notices if notice.startswith("⚠"))
    remaining = config.budget_chars
    for hit in hits:
        card = hit.card
        if card.sensitivity == "sensitive":
            lines.append(f"#{card.id}｜{card.date_text}｜（敏感卡，只给编号。确实需要再按编号读。）")
            continue
        summary = clip(card.summary, max(80, remaining))
        remaining -= len(summary)
        lines.append(f"#{card.id}｜{card.date_text}｜{clip(card.title, 60)}")
        lines.append(summary)
    lines.append("</qixi-recall>")
    return "\n".join(lines)


def run(service: Service, config: RecallConfig, prompt: Optional[str], session: str,
        state: Optional[State] = None, dry_run: bool = False) -> Outcome:
    """一轮递卡。dry_run 不记账、不写日志（给 recall-test 用）。"""
    state = state or State(config.state_dir)

    def finish(outcome: Outcome, decision: Optional[Decision] = None) -> Outcome:
        if not dry_run:
            state.log(mode=config.mode, stage=outcome.stage, reason=outcome.reason, cards=outcome.cards,
                      signal=decision.signal if decision else "",
                      prompt_chars=len(prompt) if isinstance(prompt, str) else 0, **outcome.detail)
        return outcome

    if config.mode == "off":
        return Outcome("gate", "mode_off")
    decision = decide(prompt, config.gate)
    if not decision.go:
        return finish(Outcome("gate", decision.reason), decision)

    hits, notices, vector_used, library = service.candidates(
        decision.query, k=config.pool, lazy_embed=False, query_timeout=HOOK_QUERY_TIMEOUT_S)
    detail: Dict[str, object] = {"vector_used": vector_used, "candidates": len(hits)}
    if not hits:
        return finish(Outcome("retrieve", "no_candidates", detail=detail), decision)

    rejected: Dict[str, int] = {}
    passing: List[Hit] = []
    for hit in hits:
        why_not = admitted(hit, decision.query, config)
        if not why_not and hit.card.sensitivity == "sensitive" and config.sensitive == "skip":
            why_not = "sensitive"
        if why_not:
            rejected[why_not] = rejected.get(why_not, 0) + 1
        else:
            passing.append(hit)
    detail["rejected"] = rejected
    if not passing:
        return finish(Outcome("admit", "nothing_admitted", detail=detail), decision)

    already = state.delivered(session) if session else {}
    fresh = [hit for hit in passing if already.get(str(hit.card.id)) != text_key(vector_text(hit.card))]
    detail["already_delivered"] = len(passing) - len(fresh)
    if not fresh:
        return finish(Outcome("dedupe", "all_delivered_before", detail=detail), decision)

    chosen = fresh[:max(1, config.max_cards)]
    text = assemble(chosen, notices, health_line(library), config)
    card_ids = [hit.card.id for hit in chosen]
    if config.mode == "observe":
        return finish(Outcome("observe", "would_deliver", cards=card_ids, detail=detail), decision)
    if not dry_run and session:
        state.record(session, {hit.card.id: text_key(vector_text(hit.card)) for hit in chosen})
    return finish(Outcome("deliver", "delivered", text=text, cards=card_ids, detail=detail), decision)


def hook(service_factory, config: RecallConfig, payload: dict, state: Optional[State] = None) -> str:
    """Claude Code 的 UserPromptSubmit hook。返回要写到 stdout 的一行（可能是空串）。

    不管里面出什么错，都不抛出去：hook 失败会卡住用户的这一轮。但出错时会递一行说明，并写日志。
    """
    state = state or State(config.state_dir)
    if payload.get("hook_event_name") != "UserPromptSubmit":
        return ""
    try:
        outcome = run(service_factory(), config, payload.get("prompt"), str(payload.get("session_id") or ""), state)
        text = outcome.text
    except Exception as exc:  # noqa: BLE001 - 这里就是要兜住一切，然后说出来
        try:
            state.log(mode=config.mode, stage="error", reason=type(exc).__name__, cards=[])
        except Exception:  # noqa: BLE001
            pass
        text = FAILURE_NOTE if config.mode == "on" else ""
    if not text:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}},
                      ensure_ascii=False)


def describe(outcome: Outcome, decision: Decision) -> str:
    """给 recall-test 看的说明。"""
    reasons = {
        "empty": "空的", "control_message": "是命令或系统消息", "stop_word": "里面有停止词",
        "too_little_content": "内容太少", "not_about_the_past": "不像在说往事（没有「过去词＋人称」）",
        "mode_off": "配置里关着", "explicit_past": "像在说往事", "no_candidates": "没找到任何候选", "nothing_admitted": "有候选，但没有一张够格",
        "all_delivered_before": "够格的这个会话里都递过了", "would_deliver": "会递（现在是 observe，只记不递）",
        "delivered": "递",
    }
    lines = [f"入口门：{'放行' if decision.go else '不放行'}（{reasons.get(decision.reason, decision.reason)}"
             + (f"，信号「{decision.signal}」" if decision.signal else "") + "）"]
    if decision.go:
        lines.append(f"结果：{reasons.get(outcome.reason, outcome.reason)}"
                     + (f"，卡 {'、'.join('#' + str(card) for card in outcome.cards)}" if outcome.cards else ""))
        if outcome.detail:
            lines.append("细节：" + json.dumps(outcome.detail, ensure_ascii=False))
    if outcome.text:
        lines += ["", outcome.text]
    return "\n".join(lines)
