#!/usr/bin/env python3
"""盯盘中的「需要你决定」→ 后台通知 Linda（飞书），不阻塞盯盘（2026-12-14 用户立）。

## 为什么有这个脚本

盯盘循环不允许被阻塞式提问打断（`AskUserQuestion` 会挂起回合，段结束没人分析、
没人重启下一段，密采样链当场断——见 hooks/ask_guard.py 与 SKILL.md「操作原则」第 2 条）。
但有些事确实需要让用户知道 / 让用户事后拍板（例如用户中途要求切实盘、行情出现
罕见异常、需要人为在 App 里处理某件事）。做法：**后台发一条飞书通知 + 落一条
待答记录，AI 按默认处置继续盯盘**——用户看到通知后自己回盯盘窗口说一句即可，
不回复也不影响盯盘。

## 用法

    python3 .pi/skills/trade/scripts/ask_notify.py \
        --tag live-auth \
        --question "你要求切到实盘账户：盯盘过程中不做实盘授权确认" \
        --option "停盯后确认授权" --option "继续模拟盘" \
        --default "继续模拟盘（盘后再确认）" --market us

    python3 ... --dry-run     # 只组装消息、写队列，不发飞书
    python3 ... --no-notify   # 只写队列，不发（排障用）

## 行为

1. 落待答记录 `state/pending_questions/<market>_<交易日>_<stag>_<HHMMSS>.json`
   （含问题、选项、默认处置、时间、通知结果）——停盯收尾时逐条过一遍，能在总结里
   如实写出「哪些事用户还没回」。
2. 发 Linda 飞书（复用 `notify_feishu.py` 的 lark-cli 通道、配置与 NO_PROXY 口径）。
   本脚本**不套**停盯总结的业务黑名单（通知本身就是给用户看的事项），但**做敏感
   检查**（账户号 / 密钥形态一律拒绝发送，提示改写）。
3. 去重：同 `tag` + 同问题文本在最近 10 分钟内已发过 → 不再重复发（避免刷屏）。

退出码：0 = 已处理（含去重 / 未配置飞书时跳过）；1 = 参数错 / 敏感命中 / 写队列失败；
飞书发送失败仍退出 0（输出 `notified=false` 与原因）——**通知失败绝不能阻塞盯盘**。
"""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import notify_feishu as NF  # noqa: E402  （复用飞书配置 / 发送通道 / NO_PROXY）
from session_tag import session_tag  # noqa: E402

PROJECT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "..", ".."))
QUEUE_DIR = os.path.join(PROJECT_ROOT, "state", "pending_questions")
DEDUPE_SECONDS = 600

# 敏感检查（只拦明确不该出现在通知里的东西；正文由 AI 写，写干净是它的责任）
_SENSITIVE = [
    (re.compile(r"\b\d{7}\b"), "疑似 7 位实盘账户号"),
    (re.compile(r"\b\d{17}\b"), "疑似 17 位模拟账户号"),
    (re.compile(r"\bsk-[A-Za-z0-9]{10,}"), "疑似 API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "疑似 GitHub token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "疑似 AWS key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "私钥内容"),
]


def _check_sensitive(text):
    hits = []
    for pat, label in _SENSITIVE:
        if pat.search(text):
            hits.append(label)
    return hits


def _recent_same_record(tag, question, now):
    """最近 10 分钟内是否已发过同样的问题（去重，避免刷屏）。"""
    if not os.path.isdir(QUEUE_DIR):
        return None
    cutoff = now.timestamp() - DEDUPE_SECONDS
    try:
        names = sorted(os.listdir(QUEUE_DIR), reverse=True)
    except OSError:
        return None
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(QUEUE_DIR, name)
        try:
            if os.path.getmtime(path) < cutoff:
                continue
            with open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
        except Exception:
            continue
        if rec.get("tag") == tag and rec.get("question") == question:
            return path
    return None


def _compose_body(args):
    lines = ["【盯盘中，需要你知道 / 决定】", ""]
    lines.append(f"问题：{args.question}")
    if args.options:
        lines.append("可选：")
        for i, opt in enumerate(args.options, start=1):
            lines.append(f"  {i}. {opt}")
    if args.default:
        lines.append(f"AI 已按此继续：{args.default}")
    lines.append("说明：这条由后台发出，盯盘没有中断；你直接回盯盘窗口说一句即可，不回也不影响盯盘。")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="盯盘中的待决事项 → 后台飞书通知（不阻塞）")
    ap.add_argument("--question", required=True, help="要用户知道 / 决定的问题（一句话说清）")
    ap.add_argument("--option", action="append", default=[], dest="options", help="可选项（可多次）")
    ap.add_argument("--default", help="AI 的默认处置（通知里写明，AI 按此继续盯盘）")
    ap.add_argument("--tag", default="general",
                    help="事项类别（live-auth / circuit-breaker / data-issue / general …）")
    ap.add_argument("--market", choices=["us", "hk"], help="市场（默认按当前时刻推断）")
    ap.add_argument("--dry-run", action="store_true", help="不发飞书，只组装消息 + 写队列")
    ap.add_argument("--no-notify", action="store_true", help="只写队列，不发飞书")
    args = ap.parse_args()

    now = datetime.now()
    market = args.market or NF.default_market()
    date_str = NF.trading_date(market)
    sid = os.environ.get("PI_SESSION_ID", "")
    stag = session_tag(sid)

    body = _compose_body(args)
    hits = _check_sensitive(args.question + "\n" + "\n".join(args.options) + "\n" + body)
    if hits:
        print(f"⛔ 敏感内容命中（{'、'.join(hits)}）——请改写为不含账户号 / 密钥的表述后重试",
              file=sys.stderr)
        return 1

    # —— 去重 ——
    dup = _recent_same_record(args.tag, args.question, now)
    if dup:
        print(json.dumps({"ok": True, "notified": False, "deduped": True,
                          "queue_file": dup, "reason": "10 分钟内已发过同样的问题"},
                         ensure_ascii=False))
        return 0

    record = {
        "at": now.isoformat(timespec="seconds"),
        "market": market,
        "trading_date": date_str,
        "tag": args.tag,
        "question": args.question,
        "options": args.options,
        "default": args.default,
        "session_id": sid,
        "notify": "pending",
        "message_id": "",
        "error": "",
    }

    # —— 落待答记录 ——
    os.makedirs(QUEUE_DIR, exist_ok=True)
    hhmmss = now.strftime("%H%M%S")
    base = f"{market}_{date_str}_{stag or 'manual'}_{hhmmss}"
    queue_file = os.path.join(QUEUE_DIR, f"{base}.json")
    try:
        with open(queue_file, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
    except OSError as exc:
        print(f"⛔ 待答记录写入失败：{exc}", file=sys.stderr)
        return 1

    if args.dry_run or args.no_notify:
        record["notify"] = "skipped"
        _rewrite(queue_file, record)
        print(json.dumps({"ok": True, "notified": False, "skipped": True,
                          "queue_file": queue_file, "preview": body}, ensure_ascii=False))
        return 0

    # —— 发飞书（失败不阻塞）——
    message = NF.with_session_id(body, enabled=True)
    cfg = NF.load_config()
    if cfg is None:
        record["notify"] = "no-config"
        record["error"] = f"{NF.CONFIG_PATH} 不存在"
        _rewrite(queue_file, record)
        print(json.dumps({"ok": True, "notified": False, "queue_file": queue_file,
                          "reason": "未配置飞书（按项目说明配置 feishu.local.json）"},
                         ensure_ascii=False))
        return 0
    if cfg.get("enabled") is False:
        record["notify"] = "disabled"
        _rewrite(queue_file, record)
        print(json.dumps({"ok": True, "notified": False, "queue_file": queue_file,
                          "reason": "本机飞书推送已停用（enabled=false）"}, ensure_ascii=False))
        return 0

    try:
        message_id = NF.send_via_lark(cfg, message)
        record["notify"] = "sent"
        record["message_id"] = message_id
    except Exception as exc:  # noqa: BLE001  通知失败不能阻塞盯盘
        record["notify"] = "failed"
        record["error"] = str(exc)[:300]
        _rewrite(queue_file, record)
        print(json.dumps({"ok": True, "notified": False, "queue_file": queue_file,
                          "error": record["error"]}, ensure_ascii=False))
        return 0

    _rewrite(queue_file, record)
    print(json.dumps({"ok": True, "notified": True, "queue_file": queue_file,
                      "message_id": message_id}, ensure_ascii=False))
    return 0


def _rewrite(path, record):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
