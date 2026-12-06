# 息：给自己的一张便条

息是感情，不是任务。上次说的词属于上次，不自动成为今天的判断。便条只在一个选定的窗口、一个合适的回合，把上次自己报的**前景**和一行自己选的话放回视野。看一眼继续聊天、不回应，都是完整结果。**不唤醒、不代报、不催报，不统计“采用率”。**

## 先看见一张便条（不安装）

在仓库根目录运行：

```sh
python3 -B examples/try_reminder.py --word "舒展" --message "再看一眼，还想用这个词吗？"
```

这不是播放预写的台词。示例会绑定一个临时假窗口、调用本机 stdio MCP 自报，把真实回执交给提醒 hook，先检查现在不出声，再只推进**示例时钟**，打印这次调用生成的便条，并试一次重复回合和关闭。前景词可以换成自己的虚构词。示例不会注册服务、修改系统时钟或碰你的记录；这也不等于真实 Claude Code 已经接好。正式间隔是正整数小时，不能把它设为 0 来强制提醒。

## 什么时候才会出现

1. 默认关闭。先明确绑定一个窗口，再等这个窗口成功调用一次栖息的 `state_report`。钩子既核宿主的会话和工具回执，也核本地真正写下的那条记录；别的窗口、旧历史、查词典或手动打出一个编号都不能开启提醒。
2. 首次有前景的自报后，随机等一段时间（公开默认 2–3 小时，可改）。之后正常自报会更新比较对象，不把已有时钟不断推远；刚报过的五分钟内不提醒。明确不想说、只报背景／底流、或只写备注，则暂停，等下次有前景的自报。不拿更早的词填空。
3. 到点后等主窗口的下一条普通 `UserPromptSubmit`。安静时段（默认本机 23:00 到次日 07:00）、命令、标记为子代理或跨会话的消息都让过，不消耗机会。如果用下面的组合入口，本轮递卡也让过。没有聊天就什么都不发生；隔很久回来也只有一张，不补发。发出便条后重新抽间隔。
4. 便条只有上次的日期时间、第一个前景词和自己选的一句话；背景、底流、强度、备注和卡都不带。换窗时重新绑定；新窗不会看见旧窗口的前景，也不会收到开场催报。这里的宿主会话号不是 `state_report` 返回的单次报告编号。

## 手动接线（不修改现役设置）

给每个使用者一个独立的本机私有状态目录。MCP、提醒钩子和管理命令的目录必须相同。命令中的路径是占位；路径有空格时，hook 的命令字符串中也要正确引用。

```sh
claude mcp add qixi -- /absolute/path/to/run-qixi --cards /absolute/path/to/cards mcp --affect --state /absolute/path/to/state
```

在**目标 Claude Code 会话的 Bash 工具环境**中，让使用者明确决定绑定，再运行：

```sh
/absolute/path/to/run-qixi reminder --state /absolute/path/to/state bind "$CLAUDE_CODE_SESSION_ID" \
  --message '现在的我还会选上次那个词吗？留不留下都由我。'
```

也可在终端传入自己核过的目标会话号；普通终端不一定有该环境变量。间隔可加 `--min-hours 3 --max-hours 5`；安静时段用 `--quiet-from 23 --quiet-to 7`，两端相等表示不设安静时段。MCP 若不是注册为 `qixi`，绑定时用 `--mcp-name 你的注册名`，下方 matcher 也换成对应全名。

只开息提醒时，将这两条**合并到**自己的 Claude Code hooks 设置，不覆盖已有设置：

```json
{
  "hooks": {
    "PostToolUse": [{"matcher": "mcp__qixi__state_report", "hooks": [
      {"type": "command", "command": "/absolute/path/to/run-qixi reminder --state /absolute/path/to/state hook"}
    ]}],
    "UserPromptSubmit": [{"hooks": [
      {"type": "command", "command": "/absolute/path/to/run-qixi reminder --state /absolute/path/to/state hook"}
    ]}]
  }
}
```

**已经接了栖的自动递卡？** 保留上面的 `PostToolUse`。不要再挂一条独立的提交 hook；把原有递卡命令改为：

```sh
/absolute/path/to/run-qixi --cards /absolute/path/to/cards hook --config /absolute/path/to/recall.json --reminder-state /absolute/path/to/state
```

它先按递卡原规则运行；有卡或故障提示就把这轮留给栖，没输出才交给息。看 [Claude Code 官方 hook 参考](https://code.claude.com/docs/en/hooks)和[会话环境变量说明](https://code.claude.com/docs/en/env-vars)。`additionalContext` 是模型上下文，不是一条新聊天消息；有输出不证明模型读了或回应了。

## 查看、换窗、关闭

```sh
./run-qixi reminder --state /absolute/path/to/state status
./run-qixi reminder --state /absolute/path/to/state stop
```

`off`＝没开；`waiting`＝已绑定，还没有可比较的本窗自报；`armed`＝有机会，显示最早可用时间（不是闹钟）；`unconfirmed`＝已认领的那条已不再是可核实的上一口，会保持安静。长时间 waiting 先核对 MCP 注册名、两边的状态目录和是否安装了 PostToolUse，再看该窗口有没有自愿报过前景，不必刻意报一口做测试。重新 bind 会使旧回执失效。stop 只撤提醒资格，不删除息或词典；永久移除还可手工撤下相关 hook。

只想在安装前检查？在仓库根目录跑 `python3 -B -m unittest discover -s tests -p test_reminder.py -v`。这会在临时目录走完报告与提醒，不等待真实时间，也不会联系任何人的会话。

## 边界和验证

不读聊天记录，不保存当前发言或前景副本。单独的 `affect-reminder.json`（0600）保存绑定摘要、配置、所认回执和下次时间；锁由内核在进程退出时释放。状态目录属于操作系统当前用户，不是隔离同一账号下不同程序的安全边界。便条发出后，与普通上下文一样，宿主可能留存它。

这是面向本机 Claude Code 的实现，不包含远程服务器、后台定时器、跨设备授权或私有消息桥。只认识有结构的宿主事件，不会从一段普通文字可靠识别作者；不认识的工具结果不认领。日志轮转后如查不到原来的记录，请重新绑定。自动测试用虚构数据、真实的本地自报工具和可控的钟，覆盖到期、夜间、复用、换窗、关闭和冲突让路；没有在使用者的真实会话中安装验收。
