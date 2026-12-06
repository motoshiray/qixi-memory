"""只检查一份独立拆卡工作单是否保留了关键证据关系，不给语义质量打总分。"""
import argparse
import sys
from pathlib import Path

from .batch import check, compile_batch, library, sources
from .workshop import read


def score(plan, cases):
    recorded = {}
    for u in plan["units"]:
        if u["action"] not in ("new", "append", "correct"):
            continue
        for name, a, b in u["refs"]:
            for line in range(a, b + 1):
                recorded.setdefault((name, line), set()).add(u["id"])
    results = []
    for case in cases:
        points = [recorded.get(tuple(p), set()) for p in case["points"]]
        check(points, "考题缺少锚点")
        kind = case["expect"]
        if kind == "same":
            ok = len(points) >= 2 and len(set.union(*points)) == 1 and all(points)
        elif kind == "distinct":
            ok = len(points) == 2 and all(len(x) == 1 for x in points) and points[0].isdisjoint(points[1])
        elif kind == "not_in_cards":
            ok = not any(points)
        else:
            raise ValueError("不认识的考题类型")
        results.append((case["name"], bool(ok)))
    return results


def main():
    p = argparse.ArgumentParser(description="先独立拆卡，后打开考卷核对；不改任何文件")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True, nargs="+")
    p.add_argument("--base", type=Path)
    p.add_argument("--key", type=Path, required=True)
    args = p.parse_args()
    try:
        plan, src, cases = read(args.plan), sources(args.source), read(args.key)
        compile_batch(plan, src, library(args.base))
        for case in cases:
            for name, i in case["points"]:
                check(name in src and type(i) is int and 1 <= i <= len(src[name][1])
                      and src[name][1][i-1].strip(), "考题指向不存在的原文")
        results = score(plan, cases)
        for name, ok in results:
            print(("符合" if ok else "分歧") + "：" + name)
        print("只核证据归属。摘要有没有把初判写成结论，仍要由人读；与参考裁决不同也不自动等于错。")
        return 0 if all(x[1] for x in results) else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        p.exit(2, f"无法比对：{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
