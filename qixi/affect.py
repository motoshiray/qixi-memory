"""感情这一部分（实验性，还在调试）。

它和卡库是两样东西。卡是「发生过什么」，只读；这里是 AI **自己报的**当下状态，只追加。

四个动作，顺序是有意的：
1. report   AI 用自己的话说现在的状态。系统从不替它推断。也可以报「不想说」。
2. catalog  报完之后，才能打开自己的感情词典对一对。词典是字典，不是菜单：先开口，再对词。
3. link     把刚才的某个词认到词典里的一条上（或者认不上，照实记「认不上」）；
            也可以把这次状态连到一张卡上（「这是说到那张卡时有的」）。
4. recall   按现在的状态，找回以前同一种状态时连过的卡。

记录只追加，不改写。改口就再报一次，旧的留着。
"""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import time
from typing import Dict, List, Optional, Sequence

from .library import Library
from .render import clip

LAYERS = ("foreground", "background", "undercurrent")
RECOGNITIONS = ("recognized", "uncertain", "free")
CATALOG_WINDOW_S = 60 * 60


class AffectError(ValueError):
    pass


def load_catalog(path: str) -> List[dict]:
    """词典文件：JSON 列表，每条 {id, name, gloss}。这是 AI 自己的词，由它（和它的人）自己写。"""
    if not path:
        return []
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise AffectError("感情词典要是一个 JSON 列表")
    seen = set()
    for entry in data:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("name"):
            raise AffectError("词典里每一条都要有 id 和 name")
        if entry["id"] in seen:
            raise AffectError(f"词典里 id 重复：{entry['id']}")
        seen.add(entry["id"])
    return data


class AffectLog:
    def __init__(self, directory: str, catalog_path: str = ""):
        self.directory = directory
        self.path = os.path.join(directory, "affect-log.jsonl")
        self.catalog = load_catalog(catalog_path)
        self._names = {entry["id"]: entry["name"] for entry in self.catalog}

    # ---- 存取 -------------------------------------------------------

    def _records(self) -> List[dict]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                return [json.loads(line) for line in handle if line.strip()]
        except FileNotFoundError:
            return []

    def _append(self, record: dict) -> None:
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _reports(self) -> List[dict]:
        return [record for record in self._records() if record.get("type") == "report"]

    def _report(self, report_id: str) -> dict:
        for record in self._reports():
            if record["id"] == report_id:
                return record
        raise AffectError(f"没有这条状态记录：{report_id}")

    # ---- 四个动作 ---------------------------------------------------

    def report(self, words: Optional[Sequence[dict]] = None, note: str = "", declined: bool = False,
               now: Optional[float] = None) -> str:
        cleaned = []
        for item in words or []:
            word = str((item or {}).get("word", "")).strip()
            if not word:
                raise AffectError("每个词都要有 word")
            layer = str(item.get("layer") or "foreground")
            if layer not in LAYERS:
                raise AffectError("layer 只能是 " + " / ".join(LAYERS))
            cleaned.append({"word": word[:80], "layer": layer, "intensity": str(item.get("intensity") or "")[:40]})
        if not cleaned and not declined and not note.strip():
            raise AffectError("什么都没说。要么给词，要么写一句 note，要么 declined=true（不想说也是一种回答）")
        report_id = f"r{int(now or time.time())}-{secrets.token_hex(3)}"
        self._append({"type": "report", "id": report_id, "at": int(now or time.time()),
                      "words": cleaned, "note": note[:2000], "declined": bool(declined)})
        return report_id

    def open_catalog(self, for_report_id: str, now: Optional[float] = None) -> str:
        """只有刚报完、还没对过词的那一条，才能打开词典。"""
        reports = self._reports()
        if not reports or reports[-1]["id"] != for_report_id:
            raise AffectError("词典只对你最新的一条状态开放。先报，再对词")
        if (now or time.time()) - reports[-1]["at"] > CATALOG_WINDOW_S:
            raise AffectError("这条状态是一小时以前的了。现在是什么样，重新报一次")
        if any(record.get("type") == "link" and record["report"] == for_report_id for record in self._records()):
            raise AffectError("这条状态已经对过词了")
        if not self.catalog:
            return "词典是空的（没有配置词典文件）。"
        lines = ["（字典，不是菜单。没有对得上的就说没有。）"]
        lines += [f"{entry['id']}｜{entry['name']}｜{clip(str(entry.get('gloss', '')), 80)}"
                  for entry in sorted(self.catalog, key=lambda entry: str(entry["id"]))]
        return "\n".join(lines)

    def link(self, report_id: str, index: int = 0, entry: str = "", recognition: str = "recognized",
             card: Optional[int] = None) -> str:
        report = self._report(report_id)
        if recognition not in RECOGNITIONS:
            raise AffectError("recognition 只能是 " + " / ".join(RECOGNITIONS))
        said = []
        if entry or recognition == "free":
            if not 0 <= int(index) < len(report["words"]):
                raise AffectError("index 指的那个词不存在")
            if recognition != "free" and entry not in self._names:
                raise AffectError(f"词典里没有 {entry!r}")
            self._append({"type": "link", "report": report_id, "index": int(index),
                          "entry": entry if recognition != "free" else "", "recognition": recognition,
                          "at": int(time.time())})
            said.append("记下了：认不上，留着原话" if recognition == "free"
                        else f"记下了：「{report['words'][int(index)]['word']}」→ {self._names[entry]}（{recognition}）")
        if card is not None:
            self._append({"type": "attach", "report": report_id, "card": int(card), "at": int(time.time())})
            said.append(f"记下了：这次状态连到卡 #{int(card)}")
        if not said:
            raise AffectError("要么给 entry（或 recognition=free），要么给 card")
        return "；".join(said)

    def recall(self, library: Library, report_id: str = "", k: int = 5) -> str:
        """以前同一种状态时连过的卡。只有 recognized 的词典条目和一字不差的原话算「同一种」。"""
        records = self._records()
        reports = [record for record in records if record.get("type") == "report" and not record["declined"]]
        if not reports:
            return "还没有报过状态。"
        target = self._report(report_id) if report_id else reports[-1]

        def keys(report: dict) -> Dict[str, str]:
            found = {f"word:{item['word']}": f"原话「{item['word']}」" for item in report["words"]}
            for record in records:
                if (record.get("type") == "link" and record["report"] == report["id"]
                        and record["recognition"] == "recognized" and record["entry"]):
                    found[f"entry:{record['entry']}"] = f"词典「{self._names.get(record['entry'], record['entry'])}」"
            return found

        wanted = keys(target)
        if not wanted:
            return "这条状态里没有词，没法按它找。"
        attached: Dict[str, List[int]] = {}
        for record in records:
            if record.get("type") == "attach":
                attached.setdefault(record["report"], []).append(record["card"])
        lines: List[str] = []
        seen = set()
        for report in sorted(reports, key=lambda report: -report["at"]):
            if report["id"] == target["id"] or report["at"] > target["at"]:
                continue
            shared = [label for key, label in keys(report).items() if key in wanted]
            if not shared:
                continue
            for card_id in attached.get(report["id"], []):
                card = library.cards.get(card_id)
                if card is None or card.hold or card_id in seen:
                    continue
                seen.add(card_id)
                day = time.strftime("%Y-%m-%d", time.localtime(report["at"]))
                title = "（敏感卡，只给编号）" if card.sensitivity == "sensitive" else clip(card.title, 50)
                lines.append(f"#{card.id}｜{card.date_text}｜{title}  ← {day} 那次也是{shared[0]}")
                if len(lines) >= k:
                    break
            if len(lines) >= k:
                break
        if not lines:
            return "以前没有在同一种状态下连过卡。这不说明什么，多半只是还没连过。"
        return "\n".join(["（按状态找回的卡。这是「那时候也这样」，不是「所以现在该想起它」。）"] + lines)
