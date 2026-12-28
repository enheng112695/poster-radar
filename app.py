#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import platform
import sys
from pathlib import Path

from radar import __version__
from radar.collector import collect, load_config, merged_source, prune_excess_posters
from radar.exporter import build_dataset, export_all, export_csv
from radar.server import serve
from radar.store import Store


ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "sources.json"


def _load_and_sync(config_path: Path) -> dict:
    config = load_config(config_path)
    sources = [merged_source(source, config.get("defaults", {})) for source in config["sources"]]
    with Store(ROOT / "data" / "posters.sqlite3") as store:
        store.sync_sources(sources)
        prune_excess_posters(store, sources, ROOT / "public" / "assets" / "posters")
    return config


def cmd_collect(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    result = collect(ROOT, config, source_ids=args.source or None)
    dataset = export_all(ROOT)
    export_csv(ROOT)
    print("")
    print(
        f"采集结束：{result['status']} | 新增 {result['new_items']} | "
        f"已收录 {result['existing_items']} | 跳过 {result['skipped_items']} | "
        f"成功来源 {result['ok_sources']}/{result['sources']}"
    )
    print(
        f"当前素材库：{dataset['summary']['total']} 张，"
        f"{dataset['summary']['brands']} 个品牌，"
        f"占用 {dataset['summary']['storage_bytes'] / 1024 / 1024:.1f} MB"
    )
    if result["errors"]:
        print("未完成来源：")
        for error in result["errors"]:
            print(f"  - {error}")
    return 0 if result["status"] in ("success", "partial") else 1


def cmd_build(args: argparse.Namespace) -> int:
    _load_and_sync(Path(args.config))
    dataset = export_all(ROOT)
    print(
        f"工作台数据已重建：{dataset['summary']['total']} 张海报，"
        f"{dataset['summary']['sources_ok']}/{dataset['summary']['sources_total']} 个来源正常"
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    db_path = ROOT / "data" / "posters.sqlite3"
    if not db_path.exists():
        print("尚未采集。请先运行 python3 app.py collect")
        return 1
    with Store(db_path) as store:
        dataset = build_dataset(store)
    summary = dataset["summary"]
    print(f"Poster Radar {__version__}")
    print(f"素材：{summary['total']} 张 / {summary['brands']} 个品牌 / 近 7 天新增 {summary['new_7d']} 张")
    print(f"来源：{summary['sources_ok']}/{summary['sources_total']} 正常")
    print(f"最近成功采集：{summary['last_success_at'] or '无'}")
    print("")
    for source in dataset["sources"]:
        if not source["enabled"]:
            continue
        state = source["last_status"] or "尚未采集"
        marker = "OK" if state == "ok" else "--"
        print(
            f"[{marker}] {source['brand']} · {source['campaign']} | "
            f"{source['poster_count']} 张 | {state}"
        )
        if source["last_error"]:
            print(f"     {source['last_error']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    if not (ROOT / "public" / "data.json").exists():
        _load_and_sync(Path(args.config))
        export_all(ROOT)
    server, url = serve(
        ROOT,
        port=args.port,
        open_browser=not args.no_open,
        strict_port=args.strict_port,
    )
    print(f"按 Ctrl+C 结束服务。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭工作台…")
    finally:
        server.server_close()
    return 0


def cmd_export_csv(args: argparse.Namespace) -> int:
    destination = Path(args.output).expanduser().resolve() if args.output else None
    path = export_csv(ROOT, destination)
    print(f"CSV 已导出：{path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    result = collect(ROOT, config, source_ids=args.source or None)
    export_all(ROOT)
    if result["status"] not in ("success", "partial"):
        print("采集失败，未启动工作台。", file=sys.stderr)
        return 1
    args.no_open = False
    args.strict_port = False
    return cmd_serve(args)


def _plist_payload(root: Path, hour: int, minute: int) -> str:
    python = sys.executable
    log_path = root / "data" / "collector.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.poster-radar.collector</string>
  <key>ProgramArguments</key>
  <array>
    <string>{html.escape(python)}</string>
    <string>{html.escape(str(root / "app.py"))}</string>
    <string>collect</string>
  </array>
  <key>WorkingDirectory</key>
  <string>{html.escape(str(root))}</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>{hour}</integer>
    <key>Minute</key>
    <integer>{minute}</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>{html.escape(str(log_path))}</string>
  <key>StandardErrorPath</key>
  <string>{html.escape(str(log_path))}</string>
  <key>RunAtLoad</key>
  <false/>
</dict>
</plist>
"""


def cmd_schedule(args: argparse.Namespace) -> int:
    hour, minute = args.time.split(":", 1)
    hour_i, minute_i = int(hour), int(minute)
    if not (0 <= hour_i <= 23 and 0 <= minute_i <= 59):
        raise SystemExit("时间格式应为 HH:MM，例如 09:00")
    schedule_dir = ROOT / "schedule"
    schedule_dir.mkdir(parents=True, exist_ok=True)
    plist_path = schedule_dir / "com.local.poster-radar.collector.plist"
    plist_path.write_text(_plist_payload(ROOT, hour_i, minute_i), encoding="utf-8")
    print(f"已生成定时任务配置：{plist_path}")
    if platform.system() == "Darwin":
        print("")
        print("在 macOS 上启用每日后台采集：")
        print(
            f'  cp "{plist_path}" ~/Library/LaunchAgents/ && '
            "launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.poster-radar.collector.plist"
        )
        print("停用：")
        print(
            "  launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.local.poster-radar.collector.plist"
        )
        print(f"日志：{ROOT / 'data' / 'collector.log'}")
    else:
        print("其他系统可在 crontab 中安排：")
        print(f'  {minute_i} {hour_i} * * * cd "{ROOT}" && "{sys.executable}" app.py collect')
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="poster-radar",
        description="公开品宣海报定时采集与本地工作台",
    )
    parser.add_argument("--version", action="version", version=f"Poster Radar {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="抓取来源并更新素材库")
    p_collect.add_argument("--config", default=str(DEFAULT_CONFIG), help="来源配置文件")
    p_collect.add_argument("--source", action="append", help="只采集指定来源 id，可重复")
    p_collect.set_defaults(func=cmd_collect)

    p_build = sub.add_parser("build", help="从数据库重建静态工作台数据")
    p_build.add_argument("--config", default=str(DEFAULT_CONFIG), help="来源配置文件")
    p_build.set_defaults(func=cmd_build)

    p_status = sub.add_parser("status", help="查看来源与素材库状态")
    p_status.set_defaults(func=cmd_status)

    p_serve = sub.add_parser("serve", help="启动本地海报工作台")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    p_serve.add_argument("--strict-port", action="store_true", help="端口被占用时直接报错")
    p_serve.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_serve.set_defaults(func=cmd_serve)

    p_csv = sub.add_parser("export-csv", help="导出全部海报清单 CSV")
    p_csv.add_argument("--output", help="输出路径，默认 data/posters.csv")
    p_csv.set_defaults(func=cmd_export_csv)

    p_run = sub.add_parser("run", help="采集、重建并启动工作台")
    p_run.add_argument("--config", default=str(DEFAULT_CONFIG))
    p_run.add_argument("--source", action="append")
    p_run.add_argument("--port", type=int, default=8765)
    p_run.set_defaults(func=cmd_run)

    p_schedule = sub.add_parser("schedule", help="生成 macOS LaunchAgent 定时任务配置")
    p_schedule.add_argument("--time", default="09:00", help="每日采集时间，默认 09:00")
    p_schedule.set_defaults(func=cmd_schedule)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
