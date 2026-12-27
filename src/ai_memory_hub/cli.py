from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, snapshots
from .audit import audit_archive, coverage, search
from .backup import (
    create_backup,
    restore_backup,
    restore_version,
    sensitive_risk_report,
    verify_backup,
)
from .config import SetupError, load_config, require_sources, template_path
from .discovery import scan_sources
from .onboarding import catalog, demo, initialize
from .portable import restore_portable, verify_portable
from .snapshots import latest, make_snapshot, retention_preview, snapshot_dir
from .storage import validate_config
from .sync_engine import pending_review, run_sync
from .views import read_health
from .watcher import read_watcher_status, run_watcher


def _cmd_sync(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, output_dir_override=args.output)
    require_sources(cfg)
    report = run_sync(cfg, force=args.force, full_check=args.command == "check")
    if args.json:
        print(
            json.dumps(
                {k: v for k, v in report.to_dict().items() if k != "changes"},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"AI Memory Hub 同步完成 -> {report.output_dir}")
        print(
            f"  活跃记忆: {report.total_active} | 新增: {report.added} | 更新: {report.updated} "
            f"| 归档(源已删): {report.archived} | 未变化: {report.unchanged} | 耗时: {report.duration_ms}ms"
        )
        if report.errors:
            print("  错误:")
            for err in report.errors:
                print(f"    - {err}")
    return 1 if report.errors else 0


def _cmd_watch(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, output_dir_override=args.output)
    require_sources(cfg)
    run_watcher(
        cfg,
        poll_interval=args.interval,
        debounce_seconds=args.debounce,
        quiet=args.quiet,
    )
    return 0


def _cmd_sources(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, output_dir_override=args.output)
    validate_config(cfg)
    files, rows = scan_sources(cfg)
    if args.json:
        print(
            json.dumps(
                {"total_files": len(files), "sources": rows},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"已配置来源 {len(rows)} 个，发现 {len(files)} 份文件")
        for row in rows:
            print(f"{row['id']:<35} {row['status']:<12} {row['count']:>4}")
    return int(any(row["status"] == "unreachable" for row in rows))


def _restore_config(args: argparse.Namespace):
    try:
        cfg = load_config(args.config, output_dir_override=args.output)
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        if not args.offline:
            raise
        print(
            f"离线恢复。原配置不可用（{type(exc).__name__}），仅使用内置来源与指定输出保护范围。",
            file=sys.stderr,
        )
        cfg = load_config(template_path(), output_dir_override=args.output)
    validate_config(cfg)
    return cfg


def _cmd_archive(args: argparse.Namespace) -> int:
    if args.command == "verify-backup":
        print(json.dumps(verify_backup(args.path)))
        return 0
    if args.command == "restore":
        print(restore_backup(args.path, _restore_config(args)))
        return 0
    cfg = load_config(args.config, output_dir_override=args.output)
    validate_config(cfg)
    if args.command == "backup":
        print(create_backup(cfg))
    elif args.command == "restore-version":
        print(restore_version(cfg, args.id))
    else:
        print(json.dumps(sensitive_risk_report(cfg)))
    return 0


def _cmd_tools(args: argparse.Namespace) -> int:
    command = args.command
    if command == "verify-snapshot":
        print(json.dumps(verify_portable(args.path), ensure_ascii=False))
        return 0
    if command == "restore-snapshot":
        print(restore_portable(args.path, _restore_config(args)))
        return 0
    cfg = load_config(args.config, output_dir_override=args.output)
    validate_config(cfg)
    result: object
    rc = 0
    if command == "snapshot":
        state = make_snapshot(cfg, force=args.force)
        result = {**state, "path": str(snapshot_dir(cfg) / state["name"])}
    elif command == "snapshot-list":
        result = retention_preview(cfg)
    elif command == "pending":
        review = pending_review(cfg)
        if not args.details:
            review.pop("items")
        result = review
    elif command == "confirm-missing":
        require_sources(cfg)
        report = run_sync(cfg, confirm_event=args.event_id)
        result = {
            "archived": report.archived,
            "errors": report.errors,
            "active": report.total_active,
        }
        rc = int(bool(report.errors))
    elif command == "search":
        result = search(cfg, args.query, args.limit)
    elif command == "copy-snapshot":
        from .transfer import transfer

        result = transfer(cfg, args.path, args.policy, apply=args.apply)
    else:
        check = audit_archive(cfg) if command == "audit" else coverage(cfg)
        result = check
        rc = int(not check["ok"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return rc


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, output_dir_override=args.output)
    validate_config(cfg)
    watcher = read_watcher_status(cfg.output_dir)
    last_run_path = cfg.output_dir / ".ai-memory-hub" / "last_run.json"
    last_run = None
    if last_run_path.exists():
        try:
            last_run = json.loads(last_run_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            last_run = None

    if last_run:
        last_run.pop("changes", None)
    health = read_health(cfg.output_dir / ".ai-memory-hub")
    try:
        runtime = json.loads(
            (cfg.output_dir / ".ai-memory-hub/watcher-health.json").read_bytes()
        )
        if not isinstance(runtime, dict):
            runtime = {}
    except (OSError, ValueError):
        runtime = {}
    saved = latest(cfg)
    portable_error = None
    control_dir = None
    try:
        control_dir = str(snapshots.private_snapshot_dir(cfg))
        directory = snapshot_dir(cfg)
        if saved.get("name") and not directory.is_dir():
            raise FileNotFoundError("Previous snapshot directory is missing")
        portable_dir = str(directory)
    except (OSError, ValueError) as exc:
        portable_dir = None
        portable_error = {"state": "unavailable", "kind": type(exc).__name__}
    status_code = int(portable_error is not None)
    payload = {
        "runtime": runtime,
        "portable_enabled": cfg.watch.portable_snapshots,
        "portable_dir": portable_dir,
        "portable_control_dir": control_dir,
        "portable_dir_error": portable_error,
        "portable_last_verified": saved,
        "external_recovery": "unverified",
        "health": health,
        "output_dir": str(cfg.output_dir),
        "config_path": str(cfg.config_path),
        "watcher": watcher,
        "last_run": last_run,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return status_code

    state = (
        f"运行中 (PID={watcher['pid']}, 启动于 {watcher['started_at']})"
        if watcher["running"]
        else "未运行"
    )
    print(f"输出目录: {cfg.output_dir}")
    print(f"明文快照目录 {portable_dir or '不可用'}")
    if portable_error:
        print(f"当前目录检查失败 {portable_error['kind']}，历史核验仅供参考。")
    print(f"后台监听: {state}")
    print(
        f"最近完整校验 {health.get('last_full_check')} · 异常 {len(health.get('errors', []))} · 待复查 {health.get('pending_deletions', 0)}"
    )
    print(
        f"最近归档变化 {health.get('last_change')} · 监听状态 {runtime.get('state', '未知')}"
    )
    print(
        f"明文快照自动任务 {'已启用' if cfg.watch.portable_snapshots else '未启用'} · 最近制包 {saved.get('created_at') or '暂无记录'} · 最近核验 {saved.get('verified_at') or '暂无记录'}"
    )
    if saved.get("last_warning"):
        print(f"历史快照告警 {saved['last_warning']}")
    if runtime.get("snapshot_error"):
        print("最近快照任务失败，详见 status --json")
    print("外部副本与异机恢复须独立核验。")
    if last_run:
        print(
            f"最近同步: {last_run.get('finished_at')} | 活跃记忆: {last_run.get('total_active')} "
            f"| +{last_run.get('added')} ~{last_run.get('updated')} -{last_run.get('archived')} "
            f"| 耗时: {last_run.get('duration_ms')}ms"
        )
    else:
        print("最近同步: 尚未执行同步")
    return status_code


def _cmd_start(args: argparse.Namespace) -> int:
    if args.command == "demo":
        result = demo()
        if args.json:
            print(json.dumps(result))
        else:
            print(
                "Demo verified · 1 synthetic note · 2 versions · temporary files removed"
            )
            print("演示核验通过。仅使用虚构笔记，未读取个人来源。")
        return 0
    if args.command == "catalog":
        entries = catalog()
        if args.json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
        else:
            print("Available sources · 可选来源（默认全部关闭）")
            for entry in entries:
                print(f"{entry['id']:<34} {entry['root']}")
            print("\nSelect with 'ai-memory-hub init --source ID'. No folders scanned.")
        return 0
    dest, root, count = initialize(args.source, args.folder, args.output, args.config)
    print(f"Configuration  {dest}\nArchive        {root}\nSources        {count}")
    print("Plaintext archive · 明文归档。仅创建配置，尚未采集。")
    print("Preview with 'sources' before you run 'sync'.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-memory-hub",
        description="Local AI memory archive · 仅采集你选择的本机记忆和规则。",
        epilog="Start with 'ai-memory-hub demo' or 'ai-memory-hub catalog'.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--config",
        "-c",
        help="Local JSON file (default ~/.ai-memory-hub-community/config.json)",
    )
    parser.add_argument(
        "--output", "-o", help="覆盖输出汇总目录路径（默认读取配置中的 output_dir）"
    )

    sub = parser.add_subparsers(dest="command", required=True)

    for name, help_text in [
        ("audit", "只读核验归档、版本原件与导出"),
        ("coverage", "只读核对来源覆盖、配置差异与待复查记录"),
        ("search", "按标题、工具、项目和标签检索"),
        ("snapshot", "生成或核验本机私有明文 ZIP 快照"),
        ("snapshot-list", "核查本机快照并预览保留建议，不执行删除"),
        ("verify-snapshot", "离线核验明文 ZIP 快照"),
        ("restore-snapshot", "将明文快照恢复至新建私有目录"),
        ("pending", "只读查看消失记录的批次编号和数量"),
        ("confirm-missing", "核对指定批次并将缺失记录转入历史，保留原件"),
        ("copy-snapshot", "预览明文快照复制范围，显式允许时复制至指定介质"),
    ]:
        tool = sub.add_parser(name, help=help_text)
        tool.set_defaults(func=_cmd_tools)
        if name in ("verify-snapshot", "restore-snapshot", "copy-snapshot"):
            tool.add_argument("path", type=Path)
        if name == "restore-snapshot":
            tool.add_argument(
                "--offline",
                action="store_true",
                help="配置无法读取时明确允许使用内置来源保护范围",
            )
        if name == "copy-snapshot":
            tool.add_argument("--policy", type=Path, required=True)
            tool.add_argument(
                "--apply",
                action="store_true",
                help="明确同意将整份明文包复制到策略中固定的目录",
            )
        if name == "snapshot":
            tool.add_argument("--force", action="store_true", help="内容相同也重新制包")
        if name == "pending":
            tool.add_argument(
                "--details", action="store_true", help="在本机显示路径和原件哈希"
            )
        if name == "confirm-missing":
            tool.add_argument("event_id")
        if name == "search":
            tool.add_argument("query")
            tool.add_argument("--limit", type=int, default=20)
    p_sync = sub.add_parser("sync", help="执行一次增量同步与整理")
    p_sync.add_argument(
        "--force", action="store_true", help="强制重新渲染全部归档与视图"
    )
    p_sync.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_sync.set_defaults(func=_cmd_sync)

    check = sub.add_parser("check", help="全量同步并校验历史，隔离修复可恢复副本")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=_cmd_sync, force=False)
    for name, help_text in [
        ("backup", "旧版 DPAPI 备份。新明文包请用 snapshot"),
        ("verify-backup", "校验加密备份"),
        ("restore", "将备份恢复至新目录"),
        ("restore-version", "按版本 ID 恢复副本"),
        ("risks", "仅统计潜在敏感文件数"),
    ]:
        command = sub.add_parser(name, help=help_text)
        if name in ("restore", "verify-backup"):
            command.add_argument("path", type=Path)
        if name == "restore":
            command.add_argument(
                "--offline",
                action="store_true",
                help="配置损坏时使用内置保护范围，仅恢复到全新私有目录",
            )
        if name == "restore-version":
            command.add_argument("id")
        command.set_defaults(func=_cmd_archive)

    p_watch = sub.add_parser("watch", help="启动实时监听（含启动补偿扫描）")
    p_watch.add_argument(
        "--interval", type=float, default=None, help="扫描间隔秒数（默认读取配置）"
    )
    p_watch.add_argument(
        "--debounce", type=float, default=None, help="变更防抖秒数（默认读取配置）"
    )
    p_watch.add_argument(
        "--quiet", action="store_true", help="静默模式，仅写入 watcher.log"
    )
    p_watch.set_defaults(func=_cmd_watch)

    p_sources = sub.add_parser("sources", help="查看当前已识别的 AI 工具来源与文件数")
    p_sources.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_sources.set_defaults(func=_cmd_sources)

    p_status = sub.add_parser("status", help="查看后台监听状态与最近一次同步摘要")
    p_status.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    p_status.set_defaults(func=_cmd_status)

    for name, help_text in [
        ("catalog", "List selectable templates without scanning · 查看来源模板"),
        ("demo", "Try a synthetic archive · 运行隔离演示"),
    ]:
        start = sub.add_parser(name, help=help_text)
        start.add_argument("--json", action="store_true")
        start.set_defaults(func=_cmd_start)
    p_init = sub.add_parser(
        "init", aliases=["init-local-config"], help="Choose sources · 选择采集范围"
    )
    p_init.add_argument(
        "--source",
        metavar="ID",
        action="append",
        default=[],
        help="Opt in to one catalog ID. Repeat for additional sources.",
    )
    p_init.add_argument(
        "--folder", help="Include Markdown and text in one existing notes directory."
    )
    p_init.add_argument(
        "--output",
        "-o",
        default=argparse.SUPPRESS,
        help="Empty archive directory. Defaults to ~/AI-Memory-Archive.",
    )
    p_init.set_defaults(func=_cmd_start)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SetupError as exc:
        print(f"{args.command} · {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        hints = {
            "unsafe archive root": "Choose a dedicated archive outside Git working trees. 请选择独立的归档目录。",
            "unsafe private directory": "Keep private data outside Git working trees. 请把私有状态目录放在仓库之外。",
            "overlapping archive and source": "Keep the archive and the source in separate folders. 来源与归档不能相互包含。",
            "Archive transaction is pending recovery": "归档事务未完成，请执行 check 后重试。",
            "Historical original is missing or damaged": "历史原件缺失或损坏，请核验较早的加密备份。",
            "Historical original hash mismatch": "历史原件校验失败，请从已验证的备份恢复。",
            "Historical version was not uniquely found": "请从 HISTORY.md 复制唯一版本 ID。",
            "Archived file is missing or damaged": "归档视图缺失或损坏，请执行 check 后重试。",
            "Archive catalog checksum mismatch": "清单校验失败，请执行 check 检查镜像。",
            "DPAPI operation failed": "请在原 Windows 账户及原设备上核验密文。",
            "conflicting catalogs": "清单和镜像不一致，已保留两份，请比对已验证备份。",
            "unrecoverable catalog": "无法信任清单，请先隔离恢复已验证备份。",
        }
        if args.command in ("pending", "confirm-missing"):
            hints.setdefault(
                str(exc),
                "批次失效或来源不完整，未批准新批次。请先看 audit 和 coverage，再重新预览 pending。",
            )
        if args.command in (
            "verify-snapshot",
            "restore-snapshot",
            "snapshot",
            "snapshot-list",
        ):
            hints.setdefault(
                str(exc), "请检查清单一致性、原件、快照完整性、私有目录权限与磁盘空间。"
            )
        if args.command == "copy-snapshot":
            hints.setdefault(
                str(exc),
                "请核对文件哈希、来源归属、目的地和完整包授权，未核验通过时不能使用副本。",
            )
        fallback = (
            "请检查本机备份、配置与访问权限。"
            if args.command in ("backup", "restore", "verify-backup", "restore-version")
            else "请检查配置与本地健康报告。"
        )
        if isinstance(exc, PermissionError):
            fallback = "访问被拒绝，请核对当前账户的读写权限。"
        if isinstance(exc, TimeoutError):
            fallback = "归档忙，请稍后重试。"
        print(
            f"{args.command} 失败 ({type(exc).__name__})，{hints.get(str(exc), fallback)}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
