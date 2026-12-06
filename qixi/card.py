"""一张卡：解析和校验。

卡是一个 Markdown 文件：开头一段 `---` 包住的字段，后面几个二级标题分节。
字段只认一个很小的写法子集（见 cards/FORMAT.md），故意不依赖 YAML 库。

校验的原则：写坏的卡要点名报出来，不悄悄跳过，也不悄悄修好。
"""
from __future__ import annotations

import calendar
import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

REQUIRED_FIELDS = ("id", "title", "date")
KNOWN_FIELDS = REQUIRED_FIELDS + (
    "date_end", "type", "importance", "sensitivity", "hold", "tags", "source", "updated",
)
SENSITIVITY = ("normal", "sensitive")

# 节标题 → 内部名。大小写不敏感。
SECTIONS = {
    "摘要": "summary", "summary": "summary",
    "正文": "body", "body": "body",
    "修订": "revisions", "revisions": "revisions",
    "feel": "feel",
}
SUMMARY_SOFT_MAX = 600

_FRONT = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*)$")
_HEADING = re.compile(r"^##[ \t]+(.+?)[ \t]*$")
_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")
_SOURCE = re.compile(r"^(.+?):(\d+)(?:-(\d+))?$")


@dataclass
class Problem:
    """校验发现的一个问题。level 是 "error"（这张卡不能用）或 "warn"（能用，但该看一眼）。"""
    level: str
    path: str
    message: str

    def __str__(self) -> str:
        mark = "✗" if self.level == "error" else "⚠"
        return f"{mark} {self.path}: {self.message}"


@dataclass
class Card:
    id: int
    title: str
    date_start: _dt.date
    date_end: _dt.date
    date_text: str
    path: str
    type: str = "event"
    importance: Optional[int] = None
    sensitivity: str = "normal"
    hold: bool = False
    tags: List[str] = field(default_factory=list)
    source: str = ""
    updated: str = ""
    summary: str = ""
    body: str = ""
    revisions: str = ""
    feel: str = ""
    extra: Dict[str, object] = field(default_factory=dict)


def _scalar(raw: str):
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [str(_scalar(part)) for part in inner.split(",") if part.strip()]
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def parse_date(text: str) -> Tuple[_dt.date, _dt.date]:
    """`2025-03-05`、`2025-03`、`2025` → 这段时间的第一天和最后一天。"""
    match = _DATE.match(str(text).strip())
    if not match:
        raise ValueError(f"日期写法不认识：{text!r}（要 YYYY、YYYY-MM 或 YYYY-MM-DD）")
    year = int(match.group(1))
    if match.group(2) is None:
        return _dt.date(year, 1, 1), _dt.date(year, 12, 31)
    month = int(match.group(2))
    if match.group(3) is None:
        last = calendar.monthrange(year, month)[1]
        return _dt.date(year, month, 1), _dt.date(year, month, last)
    day = _dt.date(year, month, int(match.group(3)))
    return day, day


def split_front(text: str) -> Tuple[Dict[str, object], str, List[str]]:
    """拆出开头的字段和后面的正文。返回 (字段, 余下文字, 问题)。"""
    text = text.replace("\r\n", "\n").lstrip("﻿")
    match = _FRONT.match(text)
    if not match:
        return {}, text, ["开头没有用 --- 包住的字段段"]
    fields: Dict[str, object] = {}
    problems: List[str] = []
    for number, line in enumerate(match.group(1).split("\n"), start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        found = _KEY.match(line)
        if not found:
            problems.append(f"第 {number} 行不是「键: 值」的写法（不支持缩进的嵌套）")
            continue
        key = found.group(1)
        if key in fields:
            problems.append(f"字段 {key} 写了两次")
            continue
        fields[key] = _scalar(found.group(2))
    return fields, text[match.end():], problems


def split_sections(rest: str) -> Tuple[Dict[str, str], List[str]]:
    sections: Dict[str, List[str]] = {}
    problems: List[str] = []
    current: Optional[str] = None
    stray: List[str] = []
    in_fence = False
    for line in rest.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            name = SECTIONS.get(heading.group(1).strip().lower())
            if name is None:
                # 不认识的二级标题当作所在那一节的内容，不丢。
                if current is None:
                    stray.append(line)
                else:
                    sections[current].append(line)
                continue
            if name in sections:
                problems.append(f"「{heading.group(1)}」这一节出现了两次")
            current = name
            sections.setdefault(name, [])
            continue
        if current is None:
            stray.append(line)
        else:
            sections[current].append(line)
    if "".join(stray).strip():
        problems.append("第一个节标题之前有文字（它不属于任何一节，不会被读到）")
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}, problems


def parse_card(text: str, path: str) -> Tuple[Optional[Card], List[Problem]]:
    """解析一张卡。有 error 时返回 (None, 问题)。"""
    problems: List[Problem] = []

    def err(message: str) -> None:
        problems.append(Problem("error", path, message))

    def warn(message: str) -> None:
        problems.append(Problem("warn", path, message))

    fields, rest, front_problems = split_front(text)
    for message in front_problems:
        err(message)
    sections, section_problems = split_sections(rest)
    for message in section_problems:
        warn(message)

    for key in REQUIRED_FIELDS:
        if key not in fields or fields[key] in ("", None, []):
            err(f"缺必填字段 {key}")

    card_id = fields.get("id")
    if "id" in fields and (not isinstance(card_id, int) or isinstance(card_id, bool) or card_id <= 0):
        err(f"id 要是正整数，现在是 {card_id!r}")

    start = end = None
    date_text = str(fields.get("date", ""))
    if date_text:
        try:
            start, end = parse_date(date_text)
        except ValueError as exc:
            err(str(exc))
    if fields.get("date_end") not in (None, ""):
        try:
            _, end_of_range = parse_date(str(fields["date_end"]))
            if start and end_of_range < start:
                err("date_end 早于 date")
            else:
                end = end_of_range
                date_text = f"{date_text}～{fields['date_end']}"
        except ValueError as exc:
            err(str(exc))

    sensitivity = str(fields.get("sensitivity", "normal"))
    if sensitivity not in SENSITIVITY:
        err(f"sensitivity 只能是 {' / '.join(SENSITIVITY)}，现在是 {sensitivity!r}")

    hold = fields.get("hold", False)
    if not isinstance(hold, bool):
        err(f"hold 只能是 true / false，现在是 {hold!r}")

    importance = fields.get("importance")
    if importance is not None and (not isinstance(importance, int) or isinstance(importance, bool)
                                   or not 1 <= importance <= 5):
        err(f"importance 要是 1 到 5 的整数，现在是 {importance!r}")

    tags = fields.get("tags", [])
    if isinstance(tags, str):
        tags = [tags] if tags else []
    if not isinstance(tags, list):
        err("tags 要写成 [甲, 乙] 这样的列表")
        tags = []

    source = str(fields.get("source", "") or "")
    if source and not _SOURCE.match(source):
        warn(f"source 不是「文件:起行-止行」的写法：{source!r}")

    if not sections.get("summary"):
        err("缺「摘要」一节，或者它是空的")
    elif len(sections["summary"]) > SUMMARY_SOFT_MAX:
        warn(f"摘要有 {len(sections['summary'])} 字，超过建议的 {SUMMARY_SOFT_MAX} 字；递卡时会被截断")

    extra = {key: value for key, value in fields.items() if key not in KNOWN_FIELDS}
    if extra:
        warn("有不认识的字段（保留但不使用）：" + "、".join(sorted(extra)))

    if any(problem.level == "error" for problem in problems):
        return None, problems

    return Card(
        id=int(card_id), title=str(fields["title"]), date_start=start, date_end=end,
        date_text=date_text, path=path, type=str(fields.get("type", "event")),
        importance=importance, sensitivity=sensitivity, hold=bool(hold),
        tags=[str(tag) for tag in tags], source=source, updated=str(fields.get("updated", "") or ""),
        summary=sections.get("summary", ""), body=sections.get("body", ""),
        revisions=sections.get("revisions", ""), feel=sections.get("feel", ""), extra=extra,
    ), problems
