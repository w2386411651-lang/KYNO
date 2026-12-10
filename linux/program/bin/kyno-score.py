#!/usr/bin/env python3
"""Submit metrics through the installed KYNO task queue from an SSH terminal."""
import argparse
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid


def arguments():
    parser = argparse.ArgumentParser(
        prog="kyno-score", description="提交任务评分；每个指标单独排队。")
    parser.add_argument("task", metavar="任务根目录", type=Path)
    parser.add_argument("metrics", metavar="指标", nargs="+", type=str.lower,
                        help="一个或多个指标，用空格分隔")
    parser.add_argument("--round", dest="round_id", type=int, default=1, metavar="N",
                        help="评分请求轮次，默认 1；断线重试用同一轮")
    parser.add_argument("--status", action="store_true", help="只查本命令在该轮的提交记录")
    args = parser.parse_intermixed_args()
    if args.round_id < 1:
        parser.error("轮次必须是正整数")
    if not args.task.is_absolute() or ".." in args.task.parts:
        parser.error("请填写任务根目录的完整绝对路径")
    return args


def report(metric, operation, receipt):
    if receipt is None:
        print(f"{metric}  本轮无提交记录  OP={operation}", flush=True)
        return
    labels = dict(queued="排队中", running="运行中", cancelling="取消中", cancelled="已取消",
                  completed="已完成", interrupted="已中断", failed="失败")
    state = receipt["state"]
    parts = [metric, labels.get(state, state)]
    if receipt.get("total") is not None:
        parts.append(f"{receipt.get('done', 0)}/{receipt['total']}")
    for key, label in (("calculated", "新算"), ("reused", "复用"), ("unavailable", "缺分")):
        if key in receipt:
            parts.append(f"{label} {receipt[key]}")
    if receipt.get("reason"):
        parts.append(str(receipt["reason"]))
    parts.append(f"OP={operation}")
    print("  ".join(parts), flush=True)


def submit(config, helpers, source, engine, root, metric, operation):
    entry = "submit_collection.py" if source["group_id"] else "submit_task.py"
    request = dict(action="start", root=str(root), engine=engine, discovery=source, metric=metric,
                   operation=operation, workers=config["workers"], enqueue=True)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((config["scorer"], str(helpers))))
    data = gzip.compress(json.dumps(request).encode(), compresslevel=1)
    return subprocess.run([config["python"], "-B", str(helpers / entry)], input=data,
                          capture_output=True, env=env, timeout=90, check=False)


def main():
    args = arguments()
    helpers = Path(os.environ.get("KYNO_SCHEDULER", Path.home() / ".local/share/kyno/auto-pdockq2/current")).resolve(strict=True)
    sys.path.insert(0, str(helpers))
    if os.environ.get("KYNO_SERVER_CONFIG"):
        from catalog import scheduler_settings
        config = scheduler_settings()
    else:
        config = json.loads((helpers / "config.json").read_bytes())
    sys.path.insert(0, config["scorer"])
    from catalog import ENGINES, observations
    from interface_metrics.desktop import root_path
    from interface_metrics.metric_registry import METRICS
    from interface_metrics.score_operations import operation_state

    metrics = list(dict.fromkeys(args.metrics))
    unknown = [m for m in metrics if m not in METRICS]
    if unknown:
        raise ValueError(f"未知指标 {' '.join(unknown)}。可选 {' '.join(METRICS)}")
    root = root_path(str(args.task))
    source = None
    unconfirmed = False
    for metric in metrics:
        operation = uuid.uuid5(uuid.NAMESPACE_URL, f"kyno-score:{root}:{args.round_id}:{metric}").hex
        receipt = operation_state(root, operation)
        if args.status or receipt is not None:
            report(metric, operation, receipt)
            continue
        if source is None:
            state, groups, _ = observations(root)
            if state != "completed" or len(groups) != 1:
                raise ValueError(f"新请求需要已完成的单组任务。当前状态 {state}，识别到 {len(groups)} 组")
            source = groups[0][0]
        detail = ""
        try:
            reply = submit(config, helpers, source, ENGINES[source["engine"]], root, metric, operation)
            if reply.returncode:
                detail = f"提交程序退出码 {reply.returncode}"
                try:
                    message = json.loads(reply.stdout)
                    if isinstance(message, dict) and (message.get("reason") or message.get("error")):
                        detail += f" ({str(message.get('reason') or message['error'])[:200]})"
                except (ValueError, UnicodeError):
                    pass
        except subprocess.TimeoutExpired:
            detail = "等待接单超时"
        # A response can be lost after the server has committed admission.
        receipt = operation_state(root, operation)
        if receipt is None:
            print(f"{metric}  提交未确认  {detail}  OP={operation}", file=sys.stderr, flush=True)
            unconfirmed = True
        else:
            report(metric, operation, receipt)
    if unconfirmed:
        print("可原样重试本命令，已接单的指标会沿用原编号。", file=sys.stderr)
    return int(unconfirmed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, ImportError, KeyError, sqlite3.Error) as exc:
        sys.exit(f"kyno-score: {exc}")
