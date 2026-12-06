"""命令行入口。"""
from __future__ import annotations

import argparse
import json
import sys

from . import setting
from .library import load_library
from .render import render_problems
from .service import MODES, Service
from .vectors import DEFAULT_MODEL, DEFAULT_URL, VectorSettings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qixi", description="栖息：栖是记忆，息是感情。本机卡库、自报与自愿提醒。")
    parser.add_argument("--cards", default=setting("DIR"), help="栖的卡目录（QIXI_DIR）")
    parser.add_argument("--no-vector", action="store_true", help="关掉向量，只按词找")
    parser.add_argument("--ollama-url", default=setting("OLLAMA_URL", DEFAULT_URL),
                        help="本机 Ollama 地址，只接受回环地址")
    parser.add_argument("--model", default=setting("MODEL", DEFAULT_MODEL), help="向量模型名")
    parser.add_argument("--cache", default="", help="向量缓存文件（默认在 ~/.cache/qixi/ 下，可用 QIXI_CACHE 改目录）")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("validate", help="检查每张卡写得对不对；有错误时退出码是 1")

    search = commands.add_parser("search", help="按词找卡")
    search.add_argument("query")
    search.add_argument("-k", type=int, default=5)
    search.add_argument("--since", default="")
    search.add_argument("--until", default="")
    search.add_argument("--budget", type=int, default=1500)
    search.add_argument("--mode", choices=MODES, default="hybrid", help="hybrid 两路合并（默认）／lexical 只按词／vector 只按向量")
    search.add_argument("--why", action="store_true", help="每条标出两路各排第几")

    commands.add_parser("embed", help="给还没有向量的卡算向量（要本机 Ollama）")

    read = commands.add_parser("read", help="按编号读一张卡")
    read.add_argument("id", type=int)
    read.add_argument("--full", action="store_true", help="带正文、修订和 Feel")

    commands.add_parser("stats", help="卡库概况")

    for name, text in (("hook", "作为 Claude Code 的 UserPromptSubmit hook 运行：从 stdin 读一轮，决定要不要递卡"),
                       ("recall-test", "试一句话：入口门放不放行、会递哪张。不记账、不写日志"),
                       ("recall-log", "看最近几轮自动递卡停在哪一步、为什么")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--config", default=setting("RECALL_CONFIG"),
                         help="递卡配置（JSON）。不给就用默认值，默认是 observe：只记不递")
        if name == "recall-test":
            sub.add_argument("prompt")
            sub.add_argument("--as-if-on", action="store_true", help="不管配置里的 mode，按真递来演示")
        if name == "recall-log":
            sub.add_argument("-n", type=int, default=20)
        if name == "hook":
            sub.add_argument("--reminder-state", help="可选：本轮没有递卡时，才检查该目录中已启用的息提醒")
    mcp = commands.add_parser("mcp", help="以 MCP 服务运行（stdio）。卡只读")
    mcp.add_argument("--affect", action="store_true", help="实验性：加上感情状态的四个工具（会写 AI 自己的状态记录）")
    mcp.add_argument("--affect-catalog", default=setting("AFFECT_CATALOG"), help="息的自用词典（JSON）")
    mcp.add_argument("--state", default="", help="息的记录目录（默认 ~/.local/state/qixi，可用 QIXI_STATE 改）")
    from .reminder import DEFAULT_MESSAGE
    reminder = commands.add_parser("reminder", help="息 · 便条：绑定、查看、停用或检查自愿提醒，不需要卡目录")
    reminder.add_argument("--state", default="", help="与 mcp --affect 相同的本机状态目录")
    actions = reminder.add_subparsers(dest="action", required=True)
    bind = actions.add_parser("bind", help="只绑定这一个宿主会话；重新绑定会清空提醒资格")
    bind.add_argument("session")
    bind.add_argument("--min-hours", type=int, default=2)
    bind.add_argument("--max-hours", type=int, default=3)
    bind.add_argument("--quiet-from", type=int, default=23)
    bind.add_argument("--quiet-to", type=int, default=7)
    bind.add_argument("--mcp-name", default="qixi", help="注册 MCP 时实际使用的名称")
    bind.add_argument("--message", default=DEFAULT_MESSAGE, help="自己给自己的便条正文")
    for name in ("status", "stop", "hook"):
        actions.add_parser(name)
    return parser


def _hook(arguments, vectors) -> int:
    """hook 不能因为自己的问题卡住用户这一轮：任何情况都退出 0。"""
    from . import recall
    try:
        config = recall.load_config(arguments.config) if arguments.config else recall.RecallConfig()
        payload = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError, TypeError) as exc:
        # 配置或输入读不了。连日志放哪都不知道，只能说在 stderr 上。
        print(f"栖息 hook: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    line = recall.hook(lambda: Service(arguments.cards, vectors), config, payload if isinstance(payload, dict) else {})
    if line:
        sys.stdout.write(line + "\n")
    elif arguments.reminder_state:
        from .reminder import Gate
        Gate(arguments.reminder_state).event(payload, lambda s: print(s, flush=True))
    return 0


def main(argv=None) -> int:
    arguments = build_parser().parse_args(argv)
    if arguments.command == "reminder":
        from .recall import default_state_dir
        from .reminder import Gate, settings
        gate = Gate(arguments.state or default_state_dir())
        try:
            if arguments.action == "hook":
                gate.event(json.load(sys.stdin), lambda s: print(s, flush=True))
            elif arguments.action == "bind":
                try:
                    cfg = settings(arguments.min_hours, arguments.max_hours, arguments.quiet_from,
                                   arguments.quiet_to, arguments.message, arguments.mcp_name)
                except ValueError as exc:
                    # settings 的提示是固定的用法说明，不包含用户提交的便条。
                    print(f"无法绑定：{exc}", file=sys.stderr)
                    return 2
                gate.bind(arguments.session, cfg)
                print("已绑定，只等本窗下一次自己的自报。")
            elif arguments.action == "stop":
                gate.stop()
                print("提醒已关闭；息的记录保留。")
            else:
                print(gate.status())
            return 0
        except (ValueError, OSError, KeyError, TypeError) as exc:
            if arguments.action == "hook":
                return 0
            print(f"息提醒：操作未完成（{type(exc).__name__}）", file=sys.stderr)
            return 2
    if arguments.command == "hook":
        vectors = None if arguments.no_vector else VectorSettings(
            url=arguments.ollama_url, model=arguments.model, cache=arguments.cache)
        if not arguments.cards:
            print("栖息 hook: 没给卡目录", file=sys.stderr)
            return 0
        return _hook(arguments, vectors)
    if not arguments.cards:
        print("要给卡目录：--cards 目录，或设环境变量 QIXI_DIR。", file=sys.stderr)
        return 2
    vectors = None if arguments.no_vector else VectorSettings(
        url=arguments.ollama_url, model=arguments.model, cache=arguments.cache)
    try:
        if arguments.command == "validate":
            library = load_library(arguments.cards)
            print(render_problems(library))
            return 1 if library.errors else 0
        if arguments.command == "mcp":
            from .mcp_server import serve
            affect = None
            if arguments.affect:
                from .affect import AffectLog
                from .recall import default_state_dir
                affect = AffectLog(arguments.state or default_state_dir(), arguments.affect_catalog)
            return serve(Service(arguments.cards, vectors), affect=affect)
        service = Service(arguments.cards, vectors)
        if arguments.command == "search":
            print(service.search(arguments.query, k=arguments.k, since=arguments.since,
                                 until=arguments.until, budget=arguments.budget,
                                 mode=arguments.mode, why=arguments.why))
        elif arguments.command == "embed":
            message = service.embed_all()
            print(message)
            return 1 if message.startswith("✗") else 0
        elif arguments.command == "read":
            print(service.read(arguments.id, "full" if arguments.full else "summary"))
        elif arguments.command == "stats":
            print(service.stats())
        elif arguments.command in ("recall-test", "recall-log"):
            from . import gate, recall
            config = recall.load_config(arguments.config) if arguments.config else recall.RecallConfig()
            if arguments.command == "recall-log":
                rows = recall.State(config.state_dir).recent(arguments.n)
                print("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) or "还没有记录。")
            else:
                if arguments.as_if_on:
                    config.mode = "on"
                outcome = recall.run(service, config, arguments.prompt, session="", dry_run=True)
                print(recall.describe(outcome, gate.decide(arguments.prompt, config.gate)))
        return 0
    except (FileNotFoundError, ValueError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
