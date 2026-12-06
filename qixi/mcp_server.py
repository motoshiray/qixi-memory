"""最小的只读 MCP 服务（stdio，逐行 JSON-RPC 2.0），只用标准库。

只有三个读的工具。没有写卡、改卡、放开扣住的卡的工具，也不打算加：
卡是谁的记忆，就由谁（和整理卡的那道工序）去改文件。
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, Optional

from . import __version__
from .service import Service

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "card_search",
        "description": (
            "在记忆卡库里找卡（按词，加上可选的向量），返回几张候选（编号、日期、标题、摘要片段）。"
            "结果是候选不是答案：要引用或断言之前先用 card_read 读那张卡。"
            "没找到只说明这次没对上，不等于没有这件事。"
            "输出开头如果有 ⚠（卡库有写坏的文件、向量没启用、或者只是沾边），要转告用户。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要找的事，用原话里的词"},
                "k": {"type": "integer", "description": "最多几张，默认 5，上限 20"},
                "since": {"type": "string", "description": "只要这天及之后的，YYYY-MM-DD / YYYY-MM / YYYY"},
                "until": {"type": "string", "description": "只要这天及之前的"},
                "mode": {"type": "string", "enum": ["hybrid", "lexical", "vector"],
                         "description": "默认 hybrid（两路合并）"},
                "why": {"type": "boolean", "description": "每条标出词面和向量各排第几，用来判断是不是只是沾边"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "card_read",
        "description": (
            "按编号读一张卡。默认只给摘要；part=full 带正文、修订记录和 Feel。"
            "被扣住的卡不提供内容。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "part": {"type": "string", "enum": ["summary", "full"]},
            },
            "required": ["id"],
        },
    },
    {
        "name": "library_stats",
        "description": "卡库概况：收进多少张、多少扣住、日期范围、有没有写坏没收进来的文件、现在用哪种检索。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


# 感情这一部分的工具。实验性，默认不开；要在启动时加 --affect。
# 它们会写文件，但写的是 AI 自己的状态记录，不是卡。卡仍然只读。
AFFECT_TOOLS = [
    {
        "name": "state_report",
        "description": (
            "用你自己的话报一次现在的状态。没有人替你推断，也没有标准答案。"
            "words 里每个词可以带 layer（foreground 眼前的 / background 垫在底下的 / undercurrent 说不太清的）。"
            "不想说就 declined=true，那也是一种回答。记录只追加；改口就再报一次。返回这次的 report_id。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "words": {"type": "array", "items": {"type": "object", "properties": {
                    "word": {"type": "string"}, "layer": {"type": "string", "enum": ["foreground", "background", "undercurrent"]},
                    "intensity": {"type": "string"}}, "required": ["word"]}},
                "note": {"type": "string"},
                "declined": {"type": "boolean"},
            },
        },
    },
    {
        "name": "state_catalog",
        "description": "打开你自己的感情词典对一对。只对你刚报的、还没对过词的那一条开放：先开口，再对词。词典是字典，不是菜单。",
        "inputSchema": {"type": "object", "properties": {"for_report_id": {"type": "string"}}, "required": ["for_report_id"]},
    },
    {
        "name": "state_link",
        "description": (
            "把某次状态里的一个词认到词典的一条上（recognition: recognized / uncertain），或者照实记认不上（free）；"
            "也可以用 card 把这次状态连到一张卡上（「这是说到那张卡时有的」）。只追加，不改原来的记录。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_id": {"type": "string"}, "index": {"type": "integer", "description": "第几个词，从 0 起"},
                "entry": {"type": "string", "description": "词典条目的 id"},
                "recognition": {"type": "string", "enum": ["recognized", "uncertain", "free"]},
                "card": {"type": "integer"},
            },
            "required": ["report_id"],
        },
    },
    {
        "name": "state_recall",
        "description": "按你现在（或指定那次）的状态，找回以前同一种状态时连过的卡。结果是「那时候也这样」，不是「所以现在该想起它」。",
        "inputSchema": {"type": "object", "properties": {"report_id": {"type": "string"}, "k": {"type": "integer"}}},
    },
]


def _call_affect(service: Service, affect, name: str, arguments: Dict[str, Any]) -> str:
    if name == "state_report":
        report_id = affect.report(arguments.get("words"), str(arguments.get("note", "") or ""),
                                  bool(arguments.get("declined", False)))
        return f"记下了。report_id: {report_id}"
    if name == "state_catalog":
        return affect.open_catalog(str(arguments["for_report_id"]))
    if name == "state_link":
        return affect.link(str(arguments["report_id"]), int(arguments.get("index", 0) or 0),
                           str(arguments.get("entry", "") or ""), str(arguments.get("recognition", "") or "recognized"),
                           arguments.get("card"))
    if name == "state_recall":
        return affect.recall(service.live.get(), str(arguments.get("report_id", "") or ""),
                             int(arguments.get("k", 5) or 5))
    raise KeyError(name)


def _call(service: Service, name: str, arguments: Dict[str, Any]) -> str:
    if name == "card_search":
        return service.search(str(arguments.get("query", "")), k=int(arguments.get("k", 5) or 5),
                              since=str(arguments.get("since", "") or ""),
                              until=str(arguments.get("until", "") or ""),
                              mode=str(arguments.get("mode", "") or "hybrid"), why=bool(arguments.get("why", False)))
    if name == "card_read":
        return service.read(int(arguments["id"]), str(arguments.get("part", "summary") or "summary"))
    if name == "library_stats":
        return service.stats()
    raise KeyError(name)


def handle(service: Service, message: Dict[str, Any], affect=None) -> Optional[Dict[str, Any]]:
    method = message.get("method")
    request_id = message.get("id")
    is_notification = "id" not in message

    def reply(result: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def fail(code: int, text: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}

    if is_notification:
        return None
    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return reply({
            "protocolVersion": requested,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "qixi", "title": "栖息", "version": __version__},
        })
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": TOOLS + (AFFECT_TOOLS if affect is not None else [])})
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            name, arguments = str(params.get("name")), params.get("arguments") or {}
            if affect is not None and name.startswith("state_"):
                text = _call_affect(service, affect, name, arguments)
            else:
                text = _call(service, name, arguments)
            return reply({"content": [{"type": "text", "text": text}], "isError": False})
        except KeyError as exc:
            return fail(-32602, f"没有这个工具或缺参数：{exc}")
        except (ValueError, TypeError, FileNotFoundError) as exc:
            # 用错了、或者卡目录出了问题：照实告诉调用方，不装作没结果。
            return reply({"content": [{"type": "text", "text": f"✗ {exc}"}], "isError": True})
    return fail(-32601, f"不支持的方法：{method}")


def serve(service: Service, stdin=None, stdout=None, affect=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "不是合法的 JSON"}}
        else:
            response = handle(service, message, affect) if isinstance(message, dict) else {
                "jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "不支持批量请求"}}
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
