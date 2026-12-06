"""入口门：这一句话要不要去翻卡。

自动递卡最容易错在这一步，而不是在找卡那一步。门开得宽，AI 每一轮都被塞进一张不相干的旧卡；
门开得窄，用户明明在说往事却什么都没递。这里的门是**偏窄**的，而且只认字面：

    同一个句段里，有一个「过去词」，又有一个「人称词」，才放行。

已知它两头都会错（见 README 的「已知限制」）。它是一个诚实的起点，不是答案。
词表全部可以在配置里换掉。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

MIN_CONTENT_CHARS = 6
MAX_FOCUS_CHARS = 600

# 总是算数的过去词。
STRONG_PAST = ("还记得", "记不记得", "不记得", "以前", "上次", "那次", "当时", "曾经", "那天",
               "remember when", "last time", "back then", "the other day")
PERSONAL = ("我们", "咱们", "咱俩", "你", "我", " we ", " you ", " i ", " our ")
STOP_WORDS = ("不要回忆", "先别回忆", "别提醒", "不要提醒", "不用递卡", "别递卡", "不要递卡", "no recall")

# 可选的收窄（narrow_before，默认关）：「之前」前面紧贴这些字，或者在句段开头、空白、标点之后，才算在说过去。
# 想法是「做完之前」「出门之前」说的是先后顺序。但它两个方向都会错：
# 「我换工作之前你帮我改的那份简历」是往事，会被挡；「9:30 之前」前面是数字，会被放。
_BEFORE_OK = frozenset("你我他她它们咱的了是在这那久早")
_QUESTION = ("吗", "么", "嘛", "吧", "多少")
_AFTER_REMEMBER = frozenset("你我咱")

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_QUOTED = re.compile(r"`[^`\n]+`|「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"\n]*\"")
_SEGMENT = re.compile(r"([^。！？!?；;\n]*)([。！？!?；;\n]+|\Z)")
_CJK = re.compile(r"[㐀-䶿一-鿿]")
_CONTENT = re.compile(r"[㐀-䶿一-鿿]|[A-Za-z0-9]{2,}")


@dataclass
class GateConfig:
    strong_past: Sequence[str] = STRONG_PAST
    personal: Sequence[str] = PERSONAL
    stop_words: Sequence[str] = STOP_WORDS
    min_content_chars: int = MIN_CONTENT_CHARS
    # 两条收窄，都没有在留出的样本上验证过。见 docs/recall.md。
    narrow_before: bool = False      # 「之前」前面紧贴实义字时不算。我们自己的复审里被反例打穿，默认关
    narrow_remember: bool = True     # 不带「还」的「记得」要有人称或疑问才算


@dataclass
class Decision:
    go: bool
    reason: str               # 机器读的短词，写进日志
    signal: str = ""          # 是哪个过去词放行的
    query: str = ""           # 送去找卡的文字（去掉了代码和引用）


def mask_embedded(text: str) -> str:
    """去掉代码块、行内代码和引号里的话：那是在引用别的东西，不是用户此刻在说的。"""
    return _QUOTED.sub(" ", _FENCE.sub(" ", text))


def content_length(text: str) -> int:
    return sum(len(match) if _CJK.match(match) else 1 for match in _CONTENT.findall(text))


def _before_counts(segment: str) -> bool:
    start = 0
    while True:
        index = segment.find("之前", start)
        if index < 0:
            return False
        previous = segment[index - 1] if index else ""
        if not previous or not _CJK.match(previous) or previous in _BEFORE_OK:
            return True
        start = index + 2


def _bare_remember_counts(segment: str, terminator: str) -> bool:
    start = 0
    while True:
        index = segment.find("记得", start)
        if index < 0:
            return False
        following = segment[index + 2:index + 3]
        rest = segment[index + 2:]
        if following in _AFTER_REMEMBER and following:
            return True
        if any(mark in rest for mark in _QUESTION) or "?" in terminator or "？" in terminator:
            return True
        start = index + 2


def past_signal(segment: str, terminator: str, config: GateConfig) -> str:
    lowered = f" {segment.lower()} "
    for word in config.strong_past:
        if word in lowered:
            return word
    if "之前" in segment and (not config.narrow_before or _before_counts(segment)):
        return "之前"
    # 「还记得／不记得／记不记得」已经在上面处理了；这里只剩不带前缀的「记得」。
    if "记得" in segment and (not config.narrow_remember or _bare_remember_counts(segment, terminator)):
        return "记得"
    return ""


def decide(prompt: Optional[str], config: Optional[GateConfig] = None) -> Decision:
    config = config or GateConfig()
    if not isinstance(prompt, str) or not prompt.strip():
        return Decision(False, "empty")
    stripped = prompt.strip()
    if stripped.startswith("/") or stripped.startswith("<"):
        return Decision(False, "control_message")
    lowered = stripped.lower()
    for word in config.stop_words:
        if word and word.lower() in lowered:
            return Decision(False, "stop_word")
    masked = mask_embedded(stripped)
    if content_length(masked) < config.min_content_chars:
        return Decision(False, "too_little_content")
    for match in _SEGMENT.finditer(masked):
        segment, terminator = match.group(1), match.group(2)
        if not segment.strip():
            continue
        signal = past_signal(segment, terminator, config)
        if not signal:
            continue
        padded = f" {segment.lower()} "
        if any(word in padded for word in config.personal):
            return Decision(True, "explicit_past", signal=signal, query=" ".join(masked.split())[:MAX_FOCUS_CHARS])
    return Decision(False, "not_about_the_past")
