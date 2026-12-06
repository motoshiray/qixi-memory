"""从通读、复核到签收的离线批次工作台。python3 -B -m cardmaker.workshop -h"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile

from qixi.library import load_library
from .__main__ import excerpt, gguf_proposer, new_text
from .batch import check, compile_batch, digest, fingerprint, library, sources, stamp, template, validated


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def proof_text(plan, src, base, output, receipt):
    lines = ["# 私有复核单（内含原文，不入库）", "", "工作单：" + receipt["plan"],
             "旧库：" + receipt["base"], "交付库：" + receipt["library"],
             "", "按行对读：谁说的？确实发生、还在打算，还是后来被纠正？"
             "有没有漏掉反证、合错主体、带出不该留下的原话？"]
    for u in plan["units"]:
        lines += ["", f"## {u['key']} · {u['action']} · {u['id'] or '不发号'}", u["reason"]]
        for name, a, b in u["refs"]:
            lines += ["", f"{name}:{a}-{b}"]
            lines.extend(f"    {i} | {src[name][1][i-1]}" for i in range(a, b+1))
    lines += ["", "## 成卡读回（真正会进入卡库的内容）",
              "核标题是否能公开、摘要单独递出是否准确，以及同一件事是否发了两次号。"]
    for rel in receipt["changed"]:
        lines += ["", "### " + rel]
        if rel in base[0]:
            old = validated(base[0][rel].decode("utf-8"), rel)
            lines += ["原摘要：" + old.summary]
        lines += ["以下是新卡面：", ""]
        lines.extend("    " + line for line in output[rel].decode("utf-8").splitlines())
    return "\n".join(lines) + "\n"


def seal(receipt, proof):
    return {"format": "cardmaker-owner-review-v1", "receipt": stamp(receipt),
            "proof": digest(proof.encode()), "library": receipt["library"]}


def worksheet(plan, proof):
    return {"format": "cardmaker-second-read-v1", "proof": digest(proof.encode()),
            "items": {u["key"]: {"verdict": "pending", "note": "", "owner_resolution": ""}
                      for u in plan["units"]}}


def checked_sheet(sheet, plan, proof):
    empty = worksheet(plan, proof)
    check(isinstance(sheet, dict) and set(sheet) == set(empty)
          and all(sheet[k] == empty[k] for k in ("format", "proof"))
          and isinstance(sheet["items"], dict) and set(sheet["items"]) == set(empty["items"]),
          "复读单不属于这份校样，或有候选漏复读")
    for key, item in sheet["items"].items():
        check(isinstance(item, dict) and set(item) == {"verdict", "note", "owner_resolution"},
              key + " 复读记录字段不对")
        check(item["verdict"] in ("agree", "owner-decide"), key + " 尚未复读或仍需返工")
        check(isinstance(item["note"], str) and item["note"].strip(), key + " 缺复读意见")
        check(isinstance(item["owner_resolution"], str) and
              (item["verdict"] != "owner-decide" or item["owner_resolution"].strip()),
              key + " 的分歧尚待主人定夺")
    return stamp(sheet)


def write_bundle(path, output, receipt):
    # 不在现役库原地发布。所有文件完整后才占用新名字。
    with tempfile.TemporaryDirectory(prefix=".cardmaker-", dir=path.parent) as tmp:
        ready = Path(tmp) / "ready"
        cards = ready / "cards"
        cards.mkdir(parents=True)
        for name, raw in output.items():
            dst = cards / name
            dst.parent.mkdir(exist_ok=True, parents=True)
            with dst.open("xb") as f:
                f.write(raw)
        check(not load_library(str(cards)).errors, "整库读回校验失败")
        check(fingerprint(library(cards)[0]) == receipt["library"], "落盘后读回指纹不一致")
        new_text(ready / "receipt.json", dump(receipt))
        path.mkdir(mode=0o700)
        try:
            os.replace(ready, path)
        except OSError:
            path.rmdir()
            raise


def verify(bundle, approval):
    check(bundle.is_dir() and not bundle.is_symlink(), "交付目录不存在或是符号链接")
    check({x.name for x in bundle.iterdir()} == {"cards", "receipt.json"}
          and not (bundle / "receipt.json").is_symlink(), "交付目录混入了陌生文件或缺少回执")
    card_root = bundle / "cards"
    check(card_root.is_dir() and not card_root.is_symlink(), "卡目录不是独立目录")
    for p in card_root.rglob("*"):
        check(not p.is_symlink() and not p.name.startswith(".") and
              (p.is_dir() or (p.is_file() and p.suffix.lower() == ".md")),
              "交付卡目录混入非卡文件、隐藏项或符号链接")
    receipt = read(bundle / "receipt.json")
    check(isinstance(approval, dict) and approval.get("format") == "cardmaker-owner-review-v1"
          and stamp(receipt) == approval.get("receipt"), "回执与主人确认的版本不符")
    files, _ = library(bundle / "cards")
    check(fingerprint(files) == receipt["library"] == approval.get("library"), "卡库指纹不符")
    return len(files)


def main(argv=None):
    p = argparse.ArgumentParser(description="整批拆卡；不用联网，不部署，不改原文或旧卡库。")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, help_ in [("read", "逐行看原文"), ("init", "首读：生成完整的候选／待判清单"),
                        ("proof", "复核：生成带证据和最终卡面的私有校样"),
                        ("worksheet", "生成按候选逐项填写的复读单"),
                        ("approve", "主人对读后确认校样"), ("release", "生成新的卡库快照和回执"),
                        ("verify", "用主人确认单复核交付物")]:
        s = sub.add_parser(name, help=help_)
        if name != "verify":
            s.add_argument("--source", type=Path, nargs="+", required=True, metavar="FILE")
        if name not in ("verify", "read"):
            s.add_argument("--base", type=Path, help="已有 Markdown 卡库；省略表示空库")
            s.add_argument("--out", type=Path, required=True, help="须为不存在的新路径")
        if name == "init":
            s.add_argument("--reserved-through", type=int, default=0, help="含已退役和预留的历史最高编号")
            s.add_argument("--date", default="", help="默认建议日期，可只填年或月")
            s.add_argument("--gguf", type=Path, help="可选本地模型，不下载")
        if name in ("proof", "worksheet", "approve", "release"):
            s.add_argument("--plan", type=Path, required=True)
        if name in ("approve", "worksheet"):
            s.add_argument("--proof", type=Path, required=True)
        if name in ("approve", "release"):
            s.add_argument("--review-sheet", type=Path, required=True)
        if name == "approve":
            s.add_argument("--owner-reviewed", action="store_true", required=True)
        if name in ("release", "verify"):
            s.add_argument("--approval", type=Path, required=True)
        if name == "verify":
            s.add_argument("bundle", type=Path)
    args = p.parse_args(argv)
    os.umask(0o077)
    try:
        if args.cmd == "verify":
            print(f"交付物与确认单一致；读回 {verify(args.bundle, read(args.approval))} 张卡。")
            return
        src = sources(args.source)
        if args.cmd == "read":
            for name, (_, lines) in src.items():
                print("=== " + name)
                for i, line in enumerate(lines, 1):
                    print(f"{i:6} | {line}")
            return
        if args.base:
            out, root = args.out.resolve(), args.base.resolve()
            check(root != out and root not in out.parents, "工作文件和交付物不能写进旧库")
        base = library(args.base)
        if args.cmd == "init":
            plan = template(src, base, args.reserved_through, args.date,
                            gguf_proposer(args.gguf) if args.gguf else excerpt)
            new_text(args.out, dump(plan))
            print(f"生成 {len(plan['units'])} 个待判单元；没写卡。")
            return
        plan = read(args.plan)
        output, receipt = compile_batch(plan, src, base)
        proof = proof_text(plan, src, base, output, receipt)
        approval = seal(receipt, proof)
        if args.cmd == "proof":
            new_text(args.out, proof)
            print("已生成私有校样；交第二读者和主人对照原文。")
        elif args.cmd == "worksheet":
            check(args.proof.read_bytes() == proof.encode(), "校样与工作单不一致")
            new_text(args.out, dump(worksheet(plan, proof)))
            print("复读单已生成，请实际读过再填写。")
        elif args.cmd == "approve":
            check(args.proof.read_bytes() == proof.encode(), "校样已过期或被改过；请另生成一份复核")
            approval["second_read"] = checked_sheet(read(args.review_sheet), plan, proof)
            new_text(args.out, dump(approval))
            print("已记录主人对这个版本的确认；尚未写卡。")
        else:
            approval["second_read"] = checked_sheet(read(args.review_sheet), plan, proof)
            check(read(args.approval) == approval, "确认单不匹配，不能落卡")
            write_bundle(args.out, output, receipt)
            print(f"新快照已写好：整库 {len(output)} 张；本批变动 {len(receipt['changed'])} 个文件。旧库未动。")
    except (ValueError, OSError, RuntimeError) as exc:
        p.exit(1, f"未完成：{exc}\n")


if __name__ == "__main__":
    main()
