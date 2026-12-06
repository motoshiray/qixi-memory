"""切词。入库和查询走同一个函数。

中日韩文字没有空格，这里把每一段连续的汉字／假名切成相邻二字组（「旧船坞」→「旧船」「船坞」）。
英文和数字整词小写。单个汉字不成词，丢掉。
"""
from __future__ import annotations

import re
from typing import List

_RUN = re.compile(
    r"[㐀-䶿一-鿿぀-ヿ가-힯]+|[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*")
_CJK = re.compile(r"[㐀-䶿一-鿿぀-ヿ가-힯]")

# 查询时拿掉的问话词和虚词。只用在查询一侧：这些词在卡里到处都是，留着只会把无关的卡顶上来。
QUERY_STOP_PHRASES = (
    "为什么", "怎么样", "怎么", "什么时候", "什么", "哪一天", "哪天", "哪次", "哪里", "是不是", "有没有",
    "还记得", "记不记得", "记得", "那次", "上次", "之前", "以前", "当时", "那天", "后来",
    "我们", "咱们", "你们", "他们", "一下", "一个", "这个", "那个", "时候", "是否", "可以", "吗", "呢", "吧", "啊",
)
ASCII_STOP = frozenset((
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "is", "was", "were", "it", "that", "this",
    "we", "you", "i", "did", "do", "what", "when", "why", "how", "with", "for",
))


# 含这些字的二字组多半是跨词边界切出来的碎片（「看的」「偏了」），只在查询一侧丢掉。
# 留着它们，一句不相干的话也能靠几个碎片「对上两个词」。
FUNCTION_CHARS = frozenset("的了吗呢吧啊呀哦嗯么着是和与也都把被")


def tokenize(text: str) -> List[str]:
    tokens: List[str] = []
    for run in _RUN.findall(text or ""):
        if _CJK.match(run):
            tokens.extend(run[index:index + 2] for index in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return tokens


def query_tokens(query: str) -> List[str]:
    """查询切词：先拿掉问话词，再切，丢掉带虚字的碎片；去重但保留顺序。"""
    text = query or ""
    for phrase in QUERY_STOP_PHRASES:
        text = text.replace(phrase, " ")
    seen = set()
    result: List[str] = []
    for token in tokenize(text):
        if token in ASCII_STOP or token in seen:
            continue
        if len(token) == 2 and (token[0] in FUNCTION_CHARS or token[1] in FUNCTION_CHARS):
            continue
        seen.add(token)
        result.append(token)
    return result
