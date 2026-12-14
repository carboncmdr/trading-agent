#!/usr/bin/env python3
"""盯盘流程禁止使用 macmini（2026-12-14 用户立，工具强制）。

## 为什么立

盯盘的采样、分析、下单、收尾全部跑在用户这台 MacBook 上；macmini 与本机是两台
独立机器（项目代码各自 clone，只有 `~/.pi/agent` 与 `~/.dev/private` 同步）。
把盯盘关键路径放到 macmini 上会引入两类故障面：① 远端不可达 / 网络抖动时盯盘直接
断；② 远端与本机的 `state/`（熔断闸、互斥 WAL、认领表）时序不一致，风控判断错位。
用户 2026-12-14 原话：本项目的盯盘流程禁止使用 macmini。

## 口径

- 盯盘流程（预热 / 采样 / 分析 / 执行 / 收尾）**一律在本机跑**；
- 拦截对象：`macmini_run` / `macmini_status` 工具，以及 bash 里直接调远端
  （`ssh mac-mini …` / `scp … mac-mini:…` / `rsync … mac-mini:…` / 本机 `macmini` CLI）；
- 盘外（复盘、开发、跑测试）不拦——本规则管的是盯盘流程。
- 边界（诚实）：macmini 上已有的两个 launchd 定时提醒（电源提醒 / 持仓提醒）属于
  「通知通道」、不是盯盘执行链，不在本守卫范围；若要连它们一起撤，另行改造。

## 用法（hook 协议，由 `.pi/extensions/trade-guards.ts` 桥接）

    echo '{"session_id": "...", "tool_name": "macmini_run"}' | python3 hooks/macmini_guard.py pretool
    echo '{"session_id": "...", "tool_name": "Bash", "tool_input": {"command": "ssh mac-mini ..."}}' \
        | python3 hooks/macmini_guard.py pretool
退出码 2 = 拦截（stderr 给 AI 替代路径）；0 = 放行。
"""

import json
import os
import re
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)

import monitor_guard as mg  # noqa: E402  （复用盯盘会话判定与盘中窗口，单一源）

# 远端调用形态：ssh / scp / rsync / sshpass 后面出现 mac-mini（各种分隔写法）
_REMOTE_RE = re.compile(
    r"(?:^|[\s;&|(])(?:ssh|scp|rsync|sshpass)\b[^\n]*\bmac[-_ ]?mini\b", re.IGNORECASE
)
# 本机 macmini CLI（命令段开头，如 `macmini df -h` / `macmini -l`）。
# 只看段首：`grep macmini …` 这类读文件 / 搜索不被误拦（usage 里的命令形态都以 macmini 开头）。
_CLI_RE = re.compile(r"(?:^|[\n;&|(])\s*macmini(?:\s|$)", re.IGNORECASE)
_TOOL_NAMES = {"macmini_run", "macmini_status"}

BLOCK_MSG = (
    "⚠️ 盯盘禁用 macmini 守卫拦截（2026-12-14 用户立）：盯盘流程禁止使用 macmini。\n"
    "原因：盯盘的采样 / 分析 / 下单 / 收尾必须跑在本机——macmini 是独立 clone，"
    "远端不可达会直接断掉盯盘，远端与本机 state/（熔断 / 互斥 / 认领）时序不一致会让风控判断错位。\n"
    "替代做法：\n"
    "  - 盯盘相关的活（采样段、行情查询、下单、收尾）一律在本机跑；几秒级命令直接跑，不往远端分流；\n"
    "  - 确实很重的开发 / 测试任务，留到停盯后（盘外）再做。\n"
    "盘外（复盘 / 开发）不受本守卫限制。"
)


def _is_macmini_action(tool_name, command):
    if tool_name in _TOOL_NAMES:
        return True
    if not command:
        return False
    return bool(_REMOTE_RE.search(command) or _CLI_RE.search(command))


def main():
    hook_type = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = json.load(sys.stdin) or {}
    except Exception:
        payload = {}
    if hook_type != "pretool":
        sys.exit(0)

    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if not _is_macmini_action(tool_name, command):
        sys.exit(0)

    sid = str(payload.get("session_id") or os.environ.get("PI_SESSION_ID", "") or "")
    # 拦条件：当前处在港美可交易窗口（盯盘流程的常规时间），或本会话被判定为盯盘会话
    try:
        in_session = mg.in_trading_session()
    except Exception:
        in_session = True
    if in_session:
        print(BLOCK_MSG, file=sys.stderr)
        sys.exit(2)
    try:
        watching = mg._is_monitoring_session(sid)
    except Exception:
        watching = True
    if watching:
        print(BLOCK_MSG, file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
