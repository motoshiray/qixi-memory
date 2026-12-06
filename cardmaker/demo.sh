#!/bin/bash
# 仅回放仓库自带的虚构案例；没有真实审阅人的签名，不是模型评测。
set -eu
cd "$(dirname "$0")/.."
demo=cardmaker/examples/workshop
work=$(mktemp -d "${TMPDIR:-/tmp}/cardmaker-demo.XXXXXXXX")
printf '示例结果在 %s\n' "$work"
args=(--source "$demo/早班.txt" "$demo/晚班.txt" --base "$demo/before")
plan="$demo/plan.reviewed.json"
sheet="$demo/second-read.example.json"
run() { python3 -B -m cardmaker.workshop "$@"; }
run init "${args[@]}" --date 2032-04 --reserved-through 26 --out "$work/first-pass.json"
run proof "${args[@]}" --plan "$plan" --out "$work/proof.md"
run worksheet "${args[@]}" --plan "$plan" --proof "$work/proof.md" --out "$work/blank-sheet.json"
# 这里用预写的虚构审阅答案演示；实际使用时，读者和主人要自己填。
run approve "${args[@]}" --plan "$plan" --proof "$work/proof.md" --review-sheet "$sheet" --owner-reviewed --out "$work/approval.json"
run release "${args[@]}" --plan "$plan" --review-sheet "$sheet" --approval "$work/approval.json" --out "$work/edition"
run verify "$work/edition" --approval "$work/approval.json"
./run-qixi --cards "$work/edition/cards" validate
./run-qixi --cards "$work/edition/cards" search '星孔 透光纸' --mode lexical
python3 -B eval/replay.py --cards "$work/edition/cards" --questions "$demo/questions.jsonl"
