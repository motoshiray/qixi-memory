"""息 · 便条。本地、可选：已绑定窗口先自报，再在自然回合收到一张便条。"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import stat
import tempfile
import time

DEFAULT_MESSAGE = "我想把现在和上次对照一下。若有变化，可以记一口；也可以继续眼前的话。"
ACK = re.compile(r"记下了。report_id: (r[0-9]+-[0-9a-f]{6})")
MAX_TAIL = 256 * 1024


def sid(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("需要宿主给出的目标 session_id")
    return hashlib.sha256(value.encode()).hexdigest()


def settings(low, high, quiet_from, quiet_to, message, mcp_name):
    if not 1 <= low <= high <= 24 * 7:
        raise ValueError("提醒间隔限 1–168 整小时，下限不能大于上限。想立即体验，请在仓库根目录运行 python3 -B examples/try_reminder.py")
    if not (0 <= quiet_from <= 23 and 0 <= quiet_to <= 23):
        raise ValueError("安静时段用 0–23 点；两端相等表示不设安静时段")
    if not message.strip() or len(message) > 400 or not message.isprintable():
        raise ValueError("便条用一行可打印的文字，最多 400 字")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mcp_name):
        raise ValueError("MCP 注册名只用字母、数字、横线或下划线")
    return dict(low=low, high=high, quiet_from=quiet_from, quiet_to=quiet_to,
                message=message, tool=f"mcp__{mcp_name}__state_report")


def report_id(response):
    if isinstance(response, dict):
        if response.get("isError") or response.get("is_error"):
            return None
        response = response.get("content", response)
    if isinstance(response, list) and len(response) == 1:
        response = response[0]
    if isinstance(response, dict) and response.get("type") == "text":
        response = response.get("text")
    match = ACK.fullmatch(response.strip()) if isinstance(response, str) else None
    return match[1] if match else None


def eligible(payload):
    text = payload.get("prompt")
    if not isinstance(text, str):
        return False
    text = text.strip()
    return bool(text and not text.lower().startswith(("/", "<", "```", "{", "[system"))
                and "cross-session-message" not in text[:400].lower()
                and payload.get("role", "user") == "user"
                and not payload.get("isSidechain") and not payload.get("is_sidechain")
                and not payload.get("agent_id") and not payload.get("agent_type"))


class Gate:
    def __init__(self, directory, clock=time.time, draw=random.SystemRandom().randint,
                 localtime=time.localtime):
        self.root = Path(directory)
        self.path = self.root / "affect-reminder.json"
        self.lock = self.root / "affect-reminder.lock"
        self.log = self.root / "affect-log.jsonl"
        self.clock, self.draw, self.localtime = clock, draw, localtime

    @contextmanager
    def locked(self, create=False, fast=False):
        if create:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
        with os.fdopen(os.open(self.lock, flags, 0o600), "r+") as h:
            fcntl.flock(h, fcntl.LOCK_EX | (fcntl.LOCK_NB if fast else 0))
            yield

    def save(self, g):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root,
                                         prefix=".affect-reminder-", delete=False) as h:
            name = h.name
            try:
                json.dump(g, h, ensure_ascii=False)
                h.flush()
                os.fsync(h.fileno())
                os.replace(name, self.path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)

    def bind(self, session, cfg):
        who = sid(session)
        with self.locked(create=True):
            try:
                with self.log.open("rb") as f:
                    fcntl.flock(f, fcntl.LOCK_SH)
                    info = os.fstat(f.fileno())
                    ident, floor = [info.st_dev, info.st_ino], info.st_size
            except FileNotFoundError:
                ident, floor = None, 0
            self.save(dict(v=1, who=who, cfg=cfg, file=ident, floor=floor, offset=-1,
                           rid=None, due=None, at=None))

    def stop(self):
        if self.path.exists():
            with self.locked():
                self.path.unlink(missing_ok=True)

    def status(self):
        if not self.path.exists():
            return "off：未绑定，不提醒。"
        with self.locked():
            g = json.loads(self.path.read_text(encoding="utf-8"))
            if g["due"] is None:
                return "waiting：已绑定，等待这个窗口自己报一口有前景的息。"
            try:
                current = self.find(g, g["rid"], by_offset=True)
            except (FileNotFoundError, ValueError):
                current = None
            if not current:
                return "unconfirmed：上次回执已不能和当前息日志对上，暂停递送；检查状态目录和宿主回调。"
        return "armed：已接上；最早机会 " + time.strftime("%Y-%m-%d %H:%M %Z", self.localtime(g["due"]))

    def find(self, g, rid, by_offset=False):
        """确认同一份日志中的真实回执。只读有上限的尾段（到期只回读该行）。"""
        with self.log.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            info = os.fstat(f.fileno())
            ident = [info.st_dev, info.st_ino]
            if not stat.S_ISREG(info.st_mode) or (g["file"] is not None and g["file"] != ident):
                return None
            if by_offset:
                f.seek(g["offset"])
            else:
                start = max(g["floor"], info.st_size - MAX_TAIL)
                f.seek(start)
                if start > g["floor"]:
                    f.readline(MAX_TAIL)
            while f.tell() < info.st_size:
                pos = f.tell()
                line = f.readline(MAX_TAIL)
                if not line.endswith(b"\n"):
                    return None
                row = json.loads(line)
                if row.get("type") == "report" and row.get("id") == rid:
                    if by_offset:
                        # 失掉了更新的回执（包括“不想说”）时，宁可沉默，
                        # 不能把更早的一口再当成“上一口”。各窗口宜用独立状态目录。
                        if info.st_size - f.tell() > MAX_TAIL:
                            return None
                        for later_line in f:
                            if json.loads(later_line).get("type") == "report":
                                return None
                    return ident, pos, row
                if by_offset:
                    break
        return None

    @staticmethod
    def foreground(row):
        if row["declined"]:
            return None
        for item in row["words"]:
            if item["layer"] == "foreground" and isinstance(item["word"], str) and item["word"].strip():
                return item["word"][:80]
        return None

    def event(self, payload, emit):
        """钩子入口：未启用不建文件；故障／抢锁不出文字，不妨碍聊天。"""
        try:
            if not self.path.is_file() or not isinstance(payload, dict):
                return
            event = payload.get("hook_event_name")
            if event not in ("PostToolUse", "UserPromptSubmit") or payload.get("agent_id") or payload.get("agent_type"):
                return
            if payload.get("isSidechain") or payload.get("is_sidechain"):
                return
            if event == "UserPromptSubmit" and not eligible(payload):
                return
            with self.locked(fast=True):
                g = json.loads(self.path.read_text(encoding="utf-8"))
                if g["v"] != 1 or g["who"] != sid(payload.get("session_id")):
                    return
                now, cfg = int(self.clock()), g["cfg"]
                def later():
                    return now + self.draw(cfg["low"] * 3600, cfg["high"] * 3600)

                if event == "PostToolUse":
                    if payload.get("tool_name") != cfg["tool"]:
                        return
                    rid = report_id(payload.get("tool_response"))
                    hit = self.find(g, rid) if rid else None
                    if not hit:
                        return
                    ident, offset, row = hit
                    if offset <= g["offset"] or not 0 <= now - row["at"] <= 300:
                        return
                    g.update(file=ident, offset=offset, at=row["at"], rid=rid)
                    g["due"] = (g["due"] or later()) if self.foreground(row) else None
                    self.save(g)
                    return
                if g["due"] is None or now < g["due"] or now - g["at"] < 300:
                    return
                hour = self.localtime(now).tm_hour
                start, end = cfg["quiet_from"], cfg["quiet_to"]
                quiet = start <= hour < end if start <= end else hour >= start or hour < end
                if quiet:
                    return
                hit = self.find(g, g["rid"], by_offset=True)
                word = self.foreground(hit[2]) if hit else None
                if not word:
                    return
                when = time.strftime("%m-%d %H:%M", self.localtime(hit[2]["at"]))
                text = ("〔息 · 给自己的便条〕\n" + when + " 记录的前景：" +
                        json.dumps(word, ensure_ascii=False) + "。那是上次的记录。\n" + cfg["message"])
                g["due"] = later()  # 无积压、无催报；先消费再输出，崩溃最多少一张。
                self.save(g)
                emit(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}},
                                ensure_ascii=False))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError):
            return
