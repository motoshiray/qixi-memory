"""批次拆卡的纯逻辑。原文和旧库只读，工作单不是卡。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from qixi.card import SECTIONS, SUMMARY_SOFT_MAX, parse_card, parse_date
from qixi.library import card_files
from .__main__ import excerpt, interval, make_draft, one_line, source_data


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(obj):
    return digest(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def sources(paths):
    found = {}
    for path in paths:
        meta, lines = source_data(path)
        check(meta["name"] not in found, "不同原文不能重名")
        found[meta["name"]] = (meta["sha256"], lines)
    check(found, "至少需要一份原文")
    return found


def library(root):
    """只加载下游可见的卡；保留原始字节，不把工作目录或索引一起搬走。"""
    files, ids = {}, {}
    if root is not None:
        check(root.is_dir(), "旧卡目录不存在")
        for path in card_files(str(root)):
            p = Path(path)
            rel = p.relative_to(root).as_posix()
            raw = p.read_bytes()
            card, problems = parse_card(raw.decode("utf-8"), rel)
            check(card is not None, f"旧卡不能读取：{rel}；先 validate 旧库")
            check(card.id not in ids, f"旧库编号冲突：{card.id}")
            files[rel], ids[card.id] = raw, rel
    return files, ids


def fingerprint(files):
    return stamp({p: digest(data) for p, data in files.items()})


def template(src, base, reserved=0, date="", propose=excerpt):
    files, ids = base
    check(type(reserved) is int and reserved >= 0, "保留号上限须为非负整数")
    plan = {"format": "cardmaker-batch-v1", "sources": {n: v[0] for n, v in src.items()},
            "base": fingerprint(files), "reserved_through": max([reserved, *ids]),
            "units": []}
    for name, (sha, lines) in src.items():
        events = make_draft({"name": name, "sha256": sha}, lines, date, propose)["events"]
        used = set()

        def add(a, b, title, summary):
            plan["units"].append(dict(key=f"u{len(plan['units'])+1}", action="pending", id=None,
                                      refs=[[name, a, b]], title=title, summary=summary, date=date,
                                      date_end="", sensitivity=None, tags=[], reason=""))
        for e in events:
            add(e["start"], e["end"], e["title"], e["summary"])
            used.update(range(e["start"], e["end"] + 1))
        # 模型漏掉或主动没有提议的段落，仍交给人判断；不等于已经读过。
        start = None
        for i, line in enumerate([*lines, ""], 1):
            if line.strip() and i not in used:
                if start is None:
                    start = i
            elif start is not None:
                add(start, i-1, "待命名：未提议的行", "")
                start = None
    return plan


def excerpt_block(refs, src):
    parts = []
    for name, a, b in refs:
        quote = "\n".join(("> " + s) if s else ">" for s in src[name][1][a-1:b])
        parts.append(f"出处：{name}:{a}-{b}\n\n{quote}")
    return "\n\n".join(parts)


def sections(text):
    """在已校验的旧卡中定位和下游相同的标题；不重新序列化旧 front matter。"""
    lines = text.splitlines(keepends=True)
    boundary = next(i for i, s in enumerate(lines[1:], 1) if s.rstrip() == "---")
    marks, fence = [], False
    for i in range(boundary + 1, len(lines)):
        s = lines[i]
        if s.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.fullmatch(r"##[ \t]+(.+?)[ \t]*", s.rstrip("\r\n"))
        if m and m[1].strip().lower() in SECTIONS:
            marks.append((SECTIONS[m[1].strip().lower()], i))
    check(len(set(k for k, _ in marks)) == len(marks), "旧卡有重复栏目，不能自动补写")
    return lines, {k: (i, marks[j+1][1] if j+1 < len(marks) else len(lines))
                   for j, (k, i) in enumerate(marks)}


def section_edit(text, key, title, value, replace=False):
    lines, spans = sections(text)
    nl = "\r\n" if "\r\n" in text else "\n"
    value = value.replace("\n", nl)
    if key in spans:
        start, end = spans[key]
        if replace:
            lines[start+1:end] = [value + nl + nl]
        else:
            lines[end:end] = [nl + value + nl + nl]
    else:
        # 在 Feel 之前补上新节，不把它当成旧 Feel 的内容。
        at = spans.get("feel", (len(lines),))[0]
        lines[at:at] = [nl + nl + "## " + title + nl + value + nl + nl]
    return "".join(lines)


def check_text(value, label, limit=None):
    value = one_line(value, label, limit)
    check(not value.startswith(("```", "## ")), label + " 不能引入 Markdown 结构")
    return value


def validated(text, path):
    card, issues = parse_card(text, path)
    check(card is not None and not any("这一节出现了两次" in p.message for p in issues),
          f"产物未通过下游格式校验：{path}")
    return card


def compile_batch(plan, src, base):
    files, ids = base
    check(isinstance(plan, dict) and set(plan) == {"format", "sources", "base", "reserved_through", "units"}
          and plan["format"] == "cardmaker-batch-v1", "批次格式不符")
    check(plan["sources"] == {n: v[0] for n, v in src.items()}, "原文、文件名或文件集合已变化")
    check(plan["base"] == fingerprint(files), "旧库已变化，请重新比对旧卡，不沿用旧裁决")
    floor = plan["reserved_through"]
    check(type(floor) is int and floor >= max(ids, default=0), "保留号上限不能低于旧库")
    check(isinstance(plan["units"], list), "units 须是列表")
    output, targets, seen, covered, report = dict(files), dict(ids), set(), {}, []
    fields = {"key", "action", "id", "refs", "title", "summary", "date", "date_end", "tags", "sensitivity", "reason"}
    actions = {"new", "append", "correct", "duplicate", "exclude", "defer"}
    for u in plan["units"]:
        check(isinstance(u, dict) and set(u) == fields, "工作单字段不符；扣住与 Feel 不是整理权限")
        key = one_line(u["key"], "候选号")
        check(key not in seen, "候选号重复：" + key)
        seen.add(key)
        action, cid = u["action"], u["id"]
        check(isinstance(action, str) and action in actions, key + " 尚未裁决")
        one_line(u["reason"], key + " 裁决理由")
        check(isinstance(u["refs"], list) and u["refs"], key + " 缺来源")
        share = action in ("new", "append", "correct")
        for ref in u["refs"]:
            check(isinstance(ref, list) and len(ref) == 3, key + " 来源格式不符")
            name, a, b = ref
            check(isinstance(name, str) and name in src, key + " 来源不在本批")
            lines = src[name][1]
            interval({"start": a, "end": b}, 1, len(lines))
            cited = [(name, i) for i in range(a, b+1) if lines[i-1].strip()]
            check(cited, key + " 引用了空段")
            for pos in cited:
                check(pos not in covered or covered[pos] == share,
                      f"{name}:{pos[1]} 同时划入落卡与不落卡范围；先收窄边界")
                covered[pos] = share
        if action in ("exclude", "defer"):
            check(cid is None, key + " 不落卡的项不分正式号")
        else:
            check(type(cid) is int and cid > 0, key + " 需要明确的目标卡号")
        report.append({"key": key, "action": action, "id": cid})

    for name, (_, lines) in src.items():
        for i, line in enumerate(lines, 1):
            check(not line.strip() or (name, i) in covered, f"未交代的原文：{name}:{i}")

    # 新卡先成形，再按审阅单顺序补写；允许指向同批新卡。
    for u in (u for u in plan["units"] if u["action"] == "new"):
        cid, refs = u["id"], u["refs"]
        check(cid > floor and cid not in targets, f"新编号重复或落在保留区：{cid}")
        rel = f"card-{cid:04d}.md"
        check(rel not in output, "目标文件名已占用：" + rel)
        title = check_text(u["title"], "标题")
        check(not title.startswith("待命名："), "标题尚未审定")
        summary = check_text(u["summary"], "摘要", SUMMARY_SOFT_MAX)
        date = one_line(u["date"], "事件日期")
        parse_date(date)
        header = ["---", f"id: {cid}", f'title: "{title}"', f'date: "{date}"']
        if u["date_end"] != "":
            end = one_line(u["date_end"], "结束日期")
            parse_date(end)
            header.append(f'date_end: "{end}"')
        check(u["sensitivity"] in ("normal", "sensitive"), "主人尚未选敏感度")
        tags = u["tags"]
        check(isinstance(tags, list), "标签须为列表")
        for t in tags:
            check(one_line(t, "标签") == t and not any(c in t for c in '[],"'), "标签不能含列表分隔符")
        if tags:
            header.append("tags: [" + ", ".join(f'"{t}"' for t in tags) + "]")
        n, a, b = refs[0]
        header.extend([f'sensitivity: {u["sensitivity"]}', f'source: "{n}:{a}-{b}"', "---"])
        block = excerpt_block(refs, src)
        text = "\n".join(header) + f"\n\n## 摘要\n{summary}\n\n## 正文\n{block}\n"
        c = validated(text, rel)
        check((c.title, c.summary, c.body, c.tags, c.feel) == (title, summary, block.strip(), tags, ""), "卡面写入有损")
        output[rel], targets[cid] = text.encode(), rel

    for u in (x for x in plan["units"] if x["action"] in ("duplicate", "append", "correct")):
        cid = u["id"]
        check(cid in targets, f"没有可指向的卡：{cid}")
        if u["action"] == "duplicate":
            continue
        rel = targets[cid]
        text = output[rel].decode("utf-8")
        old = validated(text, rel)
        check(not old.hold, f"卡 {cid} 已被主人扣住，不自动改动")
        check(u["sensitivity"] == old.sensitivity, f"卡 {cid} 的敏感度需要主人另行裁决")
        when = one_line(u["date"], "修订日期")
        parse_date(when)
        note = check_text(u["reason"], "修订理由")
        if u["action"] == "correct":
            summary = check_text(u["summary"], "更正后的整段摘要", SUMMARY_SOFT_MAX)
            check(summary != old.summary, "更正必须给出不同的、可直接递送的完整摘要")
            text = section_edit(text, "summary", "摘要", summary, True)
        else:
            summary = old.summary
        block = excerpt_block(u["refs"], src)
        text = section_edit(text, "body", "正文", block)
        text = section_edit(text, "revisions", "修订", f"- {when}：{note}")
        c = validated(text, rel)
        check((c.id, c.summary, c.feel, c.hold, c.source, c.tags, c.extra) ==
              (old.id, summary, old.feel, old.hold, old.source, old.tags, old.extra)
              and block.strip() in c.body and note in c.revisions, f"卡 {cid} 不能无损修订")
        output[rel] = text.encode()
    receipt = {"format": "cardmaker-receipt-v1", "plan": stamp(plan), "sources": plan["sources"],
               "base": plan["base"], "library": fingerprint(output),
               "reserved_through": max([floor, *targets]), "dispositions": report,
               "changed": sorted(k for k in output if output[k] != files.get(k))}
    return output, receipt
