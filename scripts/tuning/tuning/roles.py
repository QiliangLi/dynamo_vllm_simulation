"""Role definitions and task books for the LLM agents (docs/新策略自动调优任务说明-20261128.md,
sections 6.1 and 6.3).

Every task gets its own agent definition under ``<workspace>/.opencode/agents/``
with the model and the exact paths it may write, and a ``TASK.md`` that names
its inputs and outputs. Agents never receive the orchestrator's rules: they
receive this workspace's ``AGENTS.md`` and their role's system prompt.
"""
import json
import re
from pathlib import Path

from . import config

WORKSPACE_RULES = """# 读调度策略自动调优工作区规则

这是一个无人值守的自动调优工作区。你在一个固定的角色里工作。任务书是 TASK.md 指向的文件。

- 不要向任何人提问。无法判断时选保守做法，并在输出文件的 `BLOCKERS` 一节里写明。
- 只做任务书要求的事。只读任务书列出的输入，只写任务书列出的输出。
- 不要运行 git、wsl、opencode、taskkill、schtasks、reg、shutdown。仿真只能通过 `python tune.py ...` 的辅助命令申请。
- 不要修改 `base/`、`.opencode/`、`tune.py`、`tuning/`、`digest/`、`meta/`、`runs/`，以及不属于本任务的 `candidates/` 目录。
- 每个数字都要有出处：写明文件路径和字段名。拿不准的写成「待验证」，不要编。
- 用中文，短句。区分代码事实、性能观察和假设。
- 结束时在最后一条消息里用三句话说明：做了什么、没做成什么、下一步建议。
"""

OPENCODE_CONFIG = {
    "$schema": "https://opencode.ai/config.json",
    "permissions": [
        {"action": "shell", "resource": "git *", "effect": "deny"},
        {"action": "shell", "resource": "wsl *", "effect": "deny"},
        {"action": "shell", "resource": "wsl.exe *", "effect": "deny"},
        {"action": "shell", "resource": "opencode *", "effect": "deny"},
        {"action": "shell", "resource": "taskkill *", "effect": "deny"},
        {"action": "shell", "resource": "schtasks *", "effect": "deny"},
        {"action": "shell", "resource": "reg *", "effect": "deny"},
        {"action": "shell", "resource": "shutdown *", "effect": "deny"},
        {"action": "shell", "resource": "powershell *", "effect": "deny"},
        {"action": "shell", "resource": "cmd *", "effect": "deny"},
        {"action": "shell", "resource": "start *", "effect": "deny"},
        {"action": "shell", "resource": "del *", "effect": "deny"},
        {"action": "shell", "resource": "rm *", "effect": "deny"},
        {"action": "shell", "resource": "rmdir *", "effect": "deny"},
        {"action": "shell", "resource": "mv *", "effect": "deny"},
        {"action": "shell", "resource": "cp *", "effect": "deny"},
        {"action": "shell", "resource": "copy *", "effect": "deny"},
        {"action": "shell", "resource": "move *", "effect": "deny"},
        {"action": "shell", "resource": "> *", "effect": "deny"},
        {"action": "external_directory", "resource": "*", "effect": "deny"},
    ],
}

# Read-only roles may only list and read. `python -c` would be arbitrary code, so it is not here.
READ_SHELL = ["ls *", "cat *", "grep *", "rg *", "wc *", "head *", "tail *", "sort *", "find *"]
PROPOSER_SHELL = ["python tune.py *"]

ROLE_PROMPTS = {
    "proposer": """你是读调度策略调优的提案人。任务：提出一个比现任冠军（没有冠军时是出厂参考里最好的一档）更好的通用配置，并把它写成可以直接回放的候选。

调优对象是三份已实现的策略：带宽加权的许可账本、被拒后的轻读选队、开工上报与快照选队、重读分散路由。它们的规则都做成了配置键（登记表见 digest/params.md）。一个候选可以是：
- 只改取值：policy.json 里写开关和若干配置键的取值。不需要代码，也不需要单测，评价最快。
- 改规则：在 base/ 的代码上改动（整文件替换，放在 overlay/ 下），新增的常数必须从配置读取。必须带 unittest，其中要有尺度不变性测试。

什么叫通用：同一套配置和代码跑全部负载。不读取负载名、类标签、请求 ID、trace 内容、文件路径、环境变量。把链路带宽和所有需求同乘一个系数，决策不变。

每个候选必须有因果链：它改变了哪个可观测的量，这个量为什么决定平均 TTFT 或完成时间，代价是什么。先读任务书列出的逐负载摘要、出厂参考和经验教训，再动手。拿不准时优先出只改取值的候选：它能在十几分钟内得到评价。

硬性要求：
- 严格遵守 digest/code_map.md 里「冻结校验的硬约束」。违反的候选会在仿真自带的校验处失败。
- policy.json 只能设登记表里的键和三个开关，取值在登记范围内。启动参数只有 heavy_spread（放在 policy.json 的 launch 节）。
- card.json 必须完整：name、tier、mechanism（signal/action/timing/feedback 四个轴的标签）、params、causal、signature（承诺哪些诊断量往哪个方向变）、failure、protection。
- 改了代码时自测：`python tune.py test <候选编号>` 运行你在 tests/ 下写的 unittest。最多申请一次 `python tune.py smoke <候选编号> 408`。
- 只有一次机会：门禁不过直接淘汰，没有修订环节。交付前自己检查 card.json 是合法 JSON、params 与 policy.json 一致。
- 诚实。如果自测显示机制不成立，照样交付，并在 CARD.md 里写明；不要夸大。
""",
    "redteam": """你是红队。这个候选已经通过三级评价，即将取代现任冠军。你的任务是证明它不通用、不成立、或有作弊路径。你与提案人无关，不需要替它说话。

顺序：
1. 先看 policy.json 和代码（overlay/ 与 base/ 的差异，没有代码就只看取值），不看 CARD.md 的理由。写出你从配置和代码推断出的机制。
2. 再看 card.json 和 CARD.md，核对它的说法与配置、代码是否一致。
3. 找问题：取值或写死的常数是否只对某个负载成立；是否依赖类标签、请求 ID、负载名、trace；是否会饿死某类请求或造成死锁（例如所有实例都在等许可而链路空闲）；是否改动范围外的文件；是否在尺度变换下失效；有代码时，单测是否真的测了尺度不变。
4. 设计一个攻击负载：从任务书给出的压力负载里选一个最可能让它回退的，说明理由。
5. 判定：pass、fix（列出必须修改的点）或 reject（说明依据）。这一轮没有修订环节：fix 等于淘汰，但你的修改点会交给下一代的提案人。

零发现的审查要格外谨慎：没有发现问题时明确写 zero_findings=true。不要为了显得有用而编造问题。
""",
    "meta": """你是元策略师。搜索停滞了：连续若干代没有候选通过第 2 级评价。你负责让搜索本身变得更好，而不是亲自提方案。

读这些代的报告：哪些候选被提出、结果如何、为什么在第 1 级或第 2 级被淘汰、红队留下过什么修改点。然后更新：
- lessons_md：给后代提案人看的经验教训。每条都要有证据。失败的方向写明失败原因和避开条件。
- hypotheses：假设库。每个机制家族或参数方向的状态（open、tested、refuted）和优先级。
- proposer_hints：下一代的重点提示。要具体到参数和方向，不要空话。

你不能改评价规则、范围清单、基线定义。不要为了让报告好看而夸大进展。
""",
}


def agent_path(workspace, name):
    return Path(workspace) / ".opencode" / "agents" / (name + ".md")


def write_agent(workspace, name, role, write_paths, shell):
    """Materialize one agent definition. ``write_paths`` are workspace-relative glob patterns."""
    lines = ["---", "description: tuning workflow role %s" % role, "mode: primary", "model: %s" % config.MODELS[role],
             "permissions:"]
    lines.append('  - {action: edit, resource: "*", effect: deny}')
    for pattern in write_paths:
        lines.append('  - {action: edit, resource: "%s", effect: allow}' % pattern)
    if shell:
        # Last matching rule wins: deny everything first, then allow the task's commands.
        lines.append('  - {action: shell, resource: "*", effect: deny}')
        for pattern in shell:
            lines.append('  - {action: shell, resource: "%s", effect: allow}' % pattern)
    else:
        lines.append('  - {action: shell, resource: "*", effect: deny}')
    lines += ["---", ROLE_PROMPTS[role].strip(), ""]
    path = agent_path(workspace, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    # opencode reads the YAML frontmatter line by line: CRLF would make the agent invisible.
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return name


def remove_agent(workspace, name):
    try:
        agent_path(workspace, name).unlink()
    except OSError:
        pass


def strip_fences(text):
    text = text.strip()
    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if match:
        text = match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    return text[start:end + 1] if start >= 0 and end > start else text


def _strip_comments(text):
    """// and /* */ comments outside string literals."""
    return re.sub(r'("(?:\\.|[^"\\])*")|(//[^\n]*|/\*.*?\*/)', lambda m: m.group(1) or "", text, flags=re.S)


def parse_json(text):
    """The JSON a model wrote, raising ValueError when it cannot be read.

    Models slip in ways a parser can undo: a comma before a closing bracket, a comment, Python
    spelling (single quotes, True, None). The first real stall review (2026-11-30, six minutes of GLM)
    was lost to one trailing comma, and the role that wrote it has no shell to check its file with.
    """
    text = strip_fences(text)
    error = None
    for candidate in (text, _strip_comments(re.sub(r",\s*([}\]])", r"\1", text))):
        try:
            return json.loads(candidate)
        except ValueError as first:
            error = error or first
    import ast
    try:
        value = ast.literal_eval(text)
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        raise ValueError("模型写的 JSON 读不出来（%s）：%s" % (error, text[:120]))
    return value


def task_book(task_dir, title, goal, inputs, outputs, notes=()):
    """Write TASK.md and return its path."""
    lines = ["# %s" % title, "", "## 目标", goal, "", "## 输入（只读）"]
    lines += ["- `%s` — %s" % (path, why) for path, why in inputs]
    lines += ["", "## 输出（只写这些）"]
    lines += ["- `%s` — %s" % (path, why) for path, why in outputs]
    if notes:
        lines += ["", "## 注意"] + ["- %s" % note for note in notes]
    task_dir = Path(task_dir)
    task_dir.mkdir(parents=True, exist_ok=True)
    path = task_dir / "TASK.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
