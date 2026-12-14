#!/usr/bin/env python3
"""盯盘流程禁止阻塞式提问（2026-12-14 用户立，工具强制）。

## 为什么立

`AskUserQuestion` 是**阻塞**工具：调用后本回合挂起、等用户点选（用户可能在睡觉、
可能几十分钟后才看到）。盯盘循环靠「采样段结束 → AI 分析 → 写心跳 → 重启下一段」
驱动，回合一挂：段结束没人分析、没人重启下一段，40 秒密采样链当场断掉。
用户 2026-12-14 原话：禁止在盯盘过程中使用 AskUserQuestion 阻塞盯盘进程；
如果不得不问，要用后台进程让 Linda（飞书机器人）发出通知，不阻塞盯盘流程。

## 口径

- 盯盘流程中（本项目会话处于盯盘状态）**一律禁止**调用 `AskUserQuestion`（本脚本拦截）；
- 确需用户知道的事 → 用 `background_run` 跑 `.pi/skills/trade/scripts/ask_notify.py`
  后台发 Linda 飞书通知 + 写待答队列（几百毫秒返回、不阻塞），AI 按默认处置继续盯盘；
- 需要用户点选才能做的安全动作（切实盘 / 熔断重启确认）盯盘期间**一律不执行**——
  通知里写明「停盯后再确认」，盯盘期间继续用模拟盘；
- 停盯之后（收尾完成、已注销盯盘会话）`AskUserQuestion` 恢复正常可用。

## 判定

`monitor_guard._is_monitoring_session(sid)`（注册表 / 当日认领 / 当日开仓 / 当日采样
四判据任一命中）+ 盯盘注册表直查。**已知边界（诚实）**：美股盘前从 preflight 到
首段采样之间的几分钟窗口可能判不出来（四个判据都还没落），此时拦不住；代价是
「一次提问可能卡住几分钟」，不影响后续密采样链。

## 用法（hook 协议，由 `.pi/extensions/ask-question.ts` 在提问前调用）

    echo '{"session_id": "...", "tool_name": "AskUserQuestion"}' | python3 hooks/ask_guard.py pretool
退出码 2 = 拦截（stderr 是给 AI 的替代路径）；0 = 放行。
"""

import json
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)

import monitor_guard as mg  # noqa: E402  （复用盯盘会话判定，单一源）

BLOCK_MSG = (
    "⚠️ 盯盘阻塞守卫拦截（2026-12-14 用户立）：盯盘流程中禁止调用 AskUserQuestion。\n"
    "原因：它会挂起本回合等用户点选；段结束时没人分析、没人重启下一段，40 秒密采样链直接断。\n"
    "不阻塞的替代做法：\n"
    "  1) 用 background_run 跑后台通知（Linda 飞书，几百毫秒返回）：\n"
    "     python3 .pi/skills/trade/scripts/ask_notify.py --tag <事项类别> "
    "--question \"要用户知道 / 决定的事\" --option \"选项一\" --option \"选项二\" "
    "--default \"AI 默认怎么做\" --market us|hk\n"
    "  2) 通知发出后按「默认处置」继续盯盘，不要停下等回答；\n"
    "  3) 需要用户点选才能做的安全动作（切实盘 / 熔断重启）盯盘期间一律不执行——"
    "通知里写明「停盯后再确认」，继续用模拟盘。\n"
    "停盯收尾完成后 AskUserQuestion 恢复正常可用。"
)


def _registered(sid):
    """本会话是否在盯盘注册表里（preflight 盯盘注册、monitor_unregister 注销）。"""
    if not sid:
        return False
    path = os.path.join(mg.STATE_DIR, "monitor_sessions.txt")
    try:
        with open(path) as fh:
            return sid in fh.read().splitlines()
    except OSError:
        return False


def is_watch_session(sid):
    """本会话是否处在盯盘流程中。判定链异常时保守按盯盘处理（宁可多拦一次）。"""
    try:
        if mg._is_monitoring_session(sid):
            return True
    except Exception:
        return True
    return _registered(sid)


def main():
    hook_type = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = json.load(sys.stdin) or {}
    except Exception:
        payload = {}
    if hook_type != "pretool":
        sys.exit(0)
    tool_name = str(payload.get("tool_name") or "")
    if tool_name != "AskUserQuestion":
        sys.exit(0)
    sid = str(payload.get("session_id") or os.environ.get("PI_SESSION_ID", "") or "")
    if not is_watch_session(sid):
        sys.exit(0)
    print(BLOCK_MSG, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
