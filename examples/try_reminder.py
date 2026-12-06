"""一次性体验便条：真实本地报告与提醒逻辑，模拟宿主事件和经过的时间。"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qixi.reminder import Gate  # noqa: E402


def cli(args, payload=None):
    done = subprocess.run([str(ROOT / "run-qixi"), *map(str, args)], cwd=ROOT,
                          input="" if payload is None else json.dumps(payload) + "\n",
                          capture_output=True, text=True, timeout=15)
    if done.returncode:
        raise ValueError(done.stderr.strip() or "本地命令没有成功")
    return done.stdout.strip()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def demo(word, message):
    require(word == word.strip() and 1 <= len(word) <= 80 and word.isprintable(),
            "示例前景词须是 1–80 字的单行文字")
    session = "fictional-demo-session"
    turn = {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": "我们接着聊吧。"}
    with tempfile.TemporaryDirectory(prefix="qixi-reminder-demo-") as tmp:
        cards, state = Path(tmp) / "cards", Path(tmp) / "state"
        cards.mkdir()
        admin = ["reminder", "--state", state]
        cli([*admin, "bind", session, "--min-hours", 2, "--max-hours", 2,
             "--quiet-from", 0, "--quiet-to", 0, "--message", message])
        print("① " + cli([*admin, "status"]))

        # 以一次性 stdio 请求调用项目的 state_report，让它生成真正的回执。
        # 不从示例目录以外取卡、词典或状态，不连接向量服务。
        result = json.loads(cli(["--no-vector", "--cards", cards, "mcp", "--affect",
                                 "--affect-catalog", "", "--state", state],
                                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "state_report",
                                            "arguments": {"words": [{"word": word, "layer": "foreground"}]}}}))["result"]
        require(result.get("isError") is False, "示例自报没有成功")
        cli([*admin, "hook"], {"session_id": session, "hook_event_name": "PostToolUse",
                              "tool_name": "mcp__qixi__state_report", "tool_response": result})
        status = cli([*admin, "status"])
        require(status.startswith("armed"), "没有认领到这一次自报")
        print("② 自报已核实。" + status)
        require(not cli([*admin, "hook"], turn), "到期前不应有便条")

        # 只推进这个临时 Gate 的钟；不改系统时间、不编辑状态文件或生产间隔。
        now = int(time.time()) + 2 * 3600 + 1
        gate = Gate(state, clock=lambda: now)
        def submit():
            rows = []
            gate.event(turn, rows.append)
            return rows
        rows = submit()
        require(len(rows) == 1, "模拟到期后的普通聊天没有得到一张便条")
        note = json.loads(rows[0])["hookSpecificOutput"]["additionalContext"]
        require(json.dumps(word, ensure_ascii=False) in note and message in note, "便条没有用本次自报或便条文字")
        print("③ 演示时钟快进两小时，模拟聊天收到的实际便条：\n" + note)
        require(not submit(), "紧接的第二轮不应重复")
        print("④ 紧接着再聊一轮：没有重复便条。")
        cli([*admin, "stop"])
        now += 3 * 3600
        require(not submit(), "关闭后不应给便条")
        print("⑤ " + cli([*admin, "status"]) + " 再跨过一次间隔仍然安静。")
    print("本次体验结束，临时记录已清理。没有安装或验证真实宿主 hook。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--word", default="舒展", help="虚构的前景词，请勿输入真实私密内容")
    parser.add_argument("--message", default="和刚才相比，还是这个词吗？不用特意回答。", help="给虚构窗口的便条")
    args = parser.parse_args()
    try:
        demo(args.word, args.message)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(1, "演示未完成：" + str(exc) + "\n")
