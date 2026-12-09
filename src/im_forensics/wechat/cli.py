# -*- coding: utf-8 -*-
"""微信数据提取统一命令行工具 (Unified WeChat CLI)

所有子命令都直接读取微信在线 ``db_storage``，不解密副本、不复制文件。

支持规范化子命令:
    doctor  : 体检在线库、密钥与 WAL 状态
    export  : 导出聊天记录到本地文件 (支持 XLSX 或 LLM 紧凑 CSV)
    recent  : 快速查看与指定联系人的最近 N 条对话
    search  : 在聊天记录中检索关键词 (支持正则与上下文窗口)
    sns     : 导出微信朋友圈为高保真离线 HTML 网页 (支持媒体解密)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# 保证从任意工作区路径调用时均能正确导入
PKG_ROOT = Path(__file__).resolve().parent
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

try:
    from im_forensics.wechat.chat.service import ChatExportService
    from im_forensics.wechat.common.config import WeChatConfig
    from im_forensics.wechat.db import WeChatStore
    from im_forensics.wechat.sns.service import SnsExportService
    from im_forensics.db import DatabaseError, WrongKeyError
except ImportError:
    from chat.service import ChatExportService
    from common.config import WeChatConfig
    from db import WeChatStore
    from sns.service import SnsExportService
    from im_forensics.db import DatabaseError, WrongKeyError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wechat_tools",
        description="微信数据库分析与导出工具集 (WeChat Toolkit)",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True, help="可用操作模块")

    # 1. 体检子命令 (doctor)
    doctor_p = subparsers.add_parser("doctor", help="体检在线库、密钥与 WAL 状态 (不解密副本)")
    doctor_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")
    doctor_p.add_argument("--set-key", default=None, help="写入 32 字节十六进制密钥并持久化到配置")

    # 2. 聊天记录导出子命令 (export)
    export_p = subparsers.add_parser("export", help="导出聊天记录到本地文件 (支持 xlsx 或 LLM 紧凑 CSV)")
    export_p.add_argument("-c", "--contact", default=None, help="目标联系人 (微信ID/备注名/昵称/拼音)")
    export_p.add_argument("-s", "--since", default=None, help="起始时间 (例如 2026-08-01, 0801)")
    export_p.add_argument("-u", "--until", default=None, help="截止时间 (例如 2026-09-10, 0910)")
    export_p.add_argument(
        "--format", choices=["xlsx", "compact", "both"], default="xlsx",
        help="导出格式: xlsx(表格), compact(LLM紧凑CSV), both(两者兼备)"
    )
    export_p.add_argument("--session-gap", type=int, default=30, help="会话切分间隔分钟数 (默认 30 分钟)")
    export_p.add_argument("-d", "--db-dir", default=None, help="微信数据库目录 (默认自动探测)")
    export_p.add_argument("-o", "--output-dir", default=None, help="导出文件存放目录 (默认数据库父目录)")
    export_p.add_argument("--name", default=None, help="强制覆盖目标联系人在报表中的展示名")
    export_p.add_argument("--from-file", default=None, help="直接从已有 chat.xlsx 文件执行紧凑化转换")

    # 兼容别名 chat (保持向前兼容)
    chat_p = subparsers.add_parser("chat", help="[别名] 等同于 export 命令")
    chat_p.add_argument("-c", "-t", "--contact", "--target", dest="contact", required=True, help="目标联系人")
    chat_p.add_argument("-s", "--since", "--start", dest="since", default=None, help="起始时间")
    chat_p.add_argument("-u", "-e", "--until", "--end", dest="until", default=None, help="截止时间")
    chat_p.add_argument("--format", choices=["xlsx", "compact", "both"], default="xlsx", help="导出格式")
    chat_p.add_argument("--session-gap", type=int, default=30, help="会话切分间隔分钟数")
    chat_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")
    chat_p.add_argument("-o", "--output-dir", default=None, help="导出文件存放目录")
    chat_p.add_argument("--name", default=None, help="强制覆盖目标联系人的展示名")

    # 2. 快速查看最近消息 (recent)
    recent_p = subparsers.add_parser("recent", help="快速查看与指定联系人的最近 N 条对话")
    recent_p.add_argument("-c", "--contact", required=True, help="目标联系人 (微信ID/备注名/昵称/拼音)")
    recent_p.add_argument("-n", "--limit", type=int, default=20, help="显示消息条数 (默认 20)")
    recent_p.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出 (适合 Agent 解析)")
    recent_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")

    # 3. 关键词检索与上下文还原 (search)
    search_p = subparsers.add_parser("search", help="在聊天记录中检索关键词 (支持正则与上下文窗口)")
    search_p.add_argument("-q", "--query", required=True, help="检索关键词或正则表达式")
    search_p.add_argument("-c", "--contact", default=None, help="限定联系人 (默认搜索全库私聊)")
    search_p.add_argument("-C", "--context", type=int, default=0, help="匹配项前后上下文条数 (类似 grep -C)")
    search_p.add_argument("-n", "--limit", type=int, default=50, help="最大返回匹配数 (默认 50)")
    search_p.add_argument("--regex", action="store_true", help="将 query 视为正则表达式")
    search_p.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出")
    search_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")

    # 4. 关系动力学量化分析子命令 (analyze)
    analyze_p = subparsers.add_parser("analyze", help="量化分析与联系人的沟通动力学 (字数比/响应延迟/追发频次/相变拐点)")
    analyze_p.add_argument(
        "-c", "-t", "--contact", "--target", dest="contact", required=True,
        help="目标联系人 (微信ID/备注名/昵称)"
    )
    analyze_p.add_argument("-s", "--since", "--start", dest="since", default=None, help="起始时间 (例如 2026-08-01, 0801)")
    analyze_p.add_argument(
        "-u", "-e", "--until", "--end", dest="until", default=None,
        help="截止时间 (例如 2026-09-10, 0910)"
    )
    analyze_p.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出指标报表")
    analyze_p.add_argument("-o", "--output", default=None, help="将指标报表保存为 JSON 文件")
    analyze_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")

    # 5. 联系人消息总数排行榜子命令 (rank)
    rank_p = subparsers.add_parser("rank", help="全局统计所有私聊联系人的消息总数排行榜 (自动过滤群聊与服务号)")
    rank_p.add_argument("-n", "--top", "--limit", dest="limit", type=int, default=15, help="榜单展示条数 (默认 15)")
    rank_p.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出榜单数组")
    rank_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")

    # 6. 朋友圈导出子命令 (sns)
    sns_p = subparsers.add_parser("sns", help="导出微信朋友圈为高保真离线 HTML 网页 (支持 ISAAC-64 媒体解密)")
    sns_p.add_argument("-c", "-t", "--contact", "--target", dest="contact", default=None, help="目标联系人 (微信ID/备注名/昵称)")
    sns_p.add_argument("--all", action="store_true", help="导出全量好友朋友圈动态")
    sns_p.add_argument("-s", "--since", "--start", dest="since", default=None, help="起始时间 (例如 2026-08-01, 0801)")
    sns_p.add_argument("-u", "-e", "--until", "--end", dest="until", default=None, help="截止时间 (例如 2026-09-10, 0910)")
    sns_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")
    sns_p.add_argument("-o", "--output-dir", "--out-dir", dest="output_dir", default=None, help="导出目录")
    sns_p.add_argument("--out-name", default=None, help="指定生成的 HTML 文件名")
    sns_p.add_argument("--target-name", default=None, help="强制覆盖目标联系人的展示名")
    sns_p.add_argument("--download-media", action="store_true", help="并发下载图片/视频并自动解密")

    # 7. 本地图片消息导出 (media)
    media_p = subparsers.add_parser("media", help="导出联系人的本地图片消息并解密 .dat (微信 4.x AES 加密)")
    media_p.add_argument("-c", "-t", "--contact", "--target", dest="contact", required=True, help="目标联系人 (微信ID/备注名/昵称)")
    media_p.add_argument("-s", "--since", "--start", dest="since", default=None, help="起始时间 (例如 2026-08-01, 0801)")
    media_p.add_argument("-u", "-e", "--until", "--end", dest="until", default=None, help="截止时间 (例如 2026-09-10, 0910)")
    media_p.add_argument("-o", "--output-dir", "--out-dir", dest="output_dir", required=True, help="图片输出目录")
    media_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")
    media_p.add_argument("--attach-root", default=None, help="原始 msg/attach 目录 (默认从数据库目录推断)")
    media_p.add_argument("--prefer", default="hd,mid,thumb", help="清晰度优先级 (hd,mid,thumb)")
    media_p.add_argument("--ffmpeg", default=None, help="ffmpeg 可执行文件路径 (用于转换 wxgf 容器, 默认从 PATH 查找)")
    media_p.add_argument("--json", action="store_true", help="以结构化 JSON 输出结果")

    # 8. 本地语音消息导出 (voice)
    voice_p = subparsers.add_parser("voice", help="导出联系人的本地语音消息并转成 wav (微信 4.x SILK)")
    voice_p.add_argument("-c", "-t", "--contact", "--target", dest="contact", required=True, help="目标联系人 (微信ID/备注名/昵称)")
    voice_p.add_argument("-s", "--since", "--start", dest="since", default=None, help="起始时间 (例如 2026-08-01, 0801)")
    voice_p.add_argument("-u", "-e", "--until", "--end", dest="until", default=None, help="截止时间 (例如 2026-09-10, 0910)")
    voice_p.add_argument("-o", "--output-dir", "--out-dir", dest="output_dir", required=True, help="语音输出目录")
    voice_p.add_argument("-d", "--db-dir", default=None, help="微信在线 db_storage 目录")
    voice_p.add_argument("--format", dest="fmt", default="wav", choices=("wav", "silk"), help="输出格式 (wav 需要 pilk, silk 只还原封装)")
    voice_p.add_argument("--json", action="store_true", help="以结构化 JSON 输出结果")

    return parser


def handle_doctor(args: argparse.Namespace) -> None:
    config = WeChatConfig()
    provided = (args.set_key or "").strip()
    key = None
    if provided:
        try:
            key = bytes.fromhex(provided)
        except ValueError:
            key = None
        if key is None or len(key) != 32:
            print("[错误] 密钥必须是 64 位十六进制字符串（32 字节）", file=sys.stderr)
            sys.exit(1)

    store = WeChatStore.from_config(db_dir=args.db_dir, key=key or None)
    probe = "contact/contact.db"
    if not (store.db_dir / probe).is_file():
        shards = store.message_shards()
        if not shards:
            print(f"[错误] {store.db_dir} 下没有可用的数据库", file=sys.stderr)
            sys.exit(1)
        probe = shards[0].relative_to(store.db_dir).as_posix()

    try:
        store.database(probe)  # 打开即校验密钥
    except WrongKeyError:
        print("[错误] 密钥与数据库不匹配，请确认 WECHAT_DB_KEY 或 config.json", file=sys.stderr)
        sys.exit(1)

    if provided:
        config.store_key(provided)
        config.store_db_dir(store.db_dir)
        print("[完成] 密钥已校验并写入配置文件")

    try:
        fingerprint = hashlib.sha256(config.key_bytes()).hexdigest()[:16]
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        sys.exit(1)

    candidates = ["contact/contact.db", "session/session.db", "sns/sns.db"]
    candidates += [p.relative_to(store.db_dir).as_posix() for p in store.message_shards()]
    targets = [rel for rel in candidates if (store.db_dir / rel).is_file()]

    print("=" * 78)
    print("微信在线库体检")
    print("=" * 78)
    print(f"数据目录: {store.db_dir}")
    print(f"密钥指纹: {fingerprint}")
    print("-" * 78)
    print(f"{'库':<32}{'大小':>10}{'页数':>10}{'WAL页':>8}{'提交':>6}{'陈旧帧':>8}")

    total_pages = 0
    total_wal = 0
    boundary = []
    for relative in targets:
        status = store.database(relative).status()
        total_pages += status.page_count
        total_wal += status.wal_pages
        if status.blocked:
            boundary.append(relative)
        note_parts = []
        if status.blocked:
            note_parts.append("跨过锁字节页")
        if status.wal_ignored:
            note_parts.append("WAL 版本不符已忽略，实际页数未知")
        note = "".join(f"  {part}" for part in note_parts)
        print(
            f"{relative:<32}{status.size_bytes / 1048576:>9.1f}M"
            f"{status.page_count:>10}{status.wal_pages:>8}{status.wal_commits:>6}"
            f"{status.wal_stale:>8}{note}"
        )

    contact_rel = "contact/contact.db"
    if (store.db_dir / contact_rel).is_file():
        with store.connect(contact_rel) as conn:
            contacts = conn.execute("SELECT count(*) FROM contact").fetchone()[0]
    else:
        contacts = 0

    print("-" * 78)
    print(
        f"库数量 {len(targets)}，总页数（含 WAL 生效页）{total_pages}，"
        f"WAL 生效页 {total_wal}，联系人 {contacts}"
    )
    if boundary:
        lock_page = store.database(boundary[0]).layout.lock_page
        print(
            f"[注意] {', '.join(boundary)} 含 SQLite 锁字节页（第 {lock_page} 页），"
            "SQLite 不读写该页，引用到它的查询会报损坏，其余数据照常可读。"
        )
    print("提示: 所有查询都在线按页解密，不会写出任何副本文件。")
    print("=" * 78)


def handle_export(args: argparse.Namespace) -> None:
    from_file = getattr(args, "from_file", None)
    if from_file:
        try:
            from im_forensics.wechat.chat.preprocessor import process_xlsx_to_compact_csv
        except ImportError:
            from chat.preprocessor import process_xlsx_to_compact_csv
        xlsx_p = Path(from_file)
        if not xlsx_p.exists():
            print(f"[错误] 文件不存在: {xlsx_p}", file=sys.stderr)
            sys.exit(1)
        out_csv = xlsx_p.with_name(xlsx_p.stem + "_preprocessed.csv")
        out_csv, summary_p, _ = process_xlsx_to_compact_csv(xlsx_p, out_csv, session_minutes=args.session_gap)
        print(f"[预处理完成] 紧凑 CSV 已生成: {out_csv}")
        print(f"[预处理完成] 会话摘要已生成: {summary_p}")
        return

    if not args.contact:
        print("[错误] 请通过 -c / --contact 参数指定目标联系人，或通过 --from-file 指定已有 xlsx 文件", file=sys.stderr)
        sys.exit(1)

    service = ChatExportService(db_dir=args.db_dir)
    service.export(
        contact=args.contact,
        since=args.since,
        until=args.until,
        output_dir=args.output_dir,
        contact_name_override=args.name,
        export_format=args.format,
        session_minutes=args.session_gap,
    )


def handle_recent(args: argparse.Namespace) -> None:
    service = ChatExportService(db_dir=args.db_dir)
    profile, messages = service.fetch_messages(
        contact=args.contact,
        limit=args.limit,
        reverse=True,
    )
    # 按时间正序排列以便阅读
    messages.reverse()

    if args.json:
        output_data = {
            "contact": {
                "username": profile.username,
                "remark": profile.remark,
                "nick_name": profile.nick_name,
                "display_name": profile.display_name,
            },
            "count": len(messages),
            "messages": [
                {
                    "time": m["time_str"],
                    "sender": m["sender_name"],
                    "sender_wxid": m["sender_wxid"],
                    "type": m["type_label"],
                    "content": m["content"],
                }
                for m in messages
            ],
        }
        print(json.dumps(output_data, ensure_ascii=False, indent=2))
        return

    print("=" * 60)
    print(f"最近消息: {profile.display_name} (共展示 {len(messages)} 条)")
    print("=" * 60)
    for m in messages:
        t = m["time_str"]
        s = m["sender_name"]
        c = m["content"]
        if len(c) > 120:
            c = c[:115] + "..."
        print(f"[{t}] {s}: {c}")
    print("=" * 60)


def handle_search(args: argparse.Namespace) -> None:
    service = ChatExportService(db_dir=args.db_dir)
    results = service.search_messages(
        query=args.query,
        contact=args.contact,
        context=args.context,
        limit=args.limit,
        regex=args.regex,
    )

    if args.json:
        serializable = []
        for r in results:
            serializable.append({
                "contact_display_name": r["contact_display_name"],
                "contact_username": r["contact_username"],
                "match_time": r["match_message"]["time_str"],
                "match_sender": r["match_message"]["sender_name"],
                "match_content": r["match_message"]["content"],
                "context": [
                    {
                        "time": m["time_str"],
                        "sender": m["sender_name"],
                        "content": m["content"],
                    }
                    for m in r["context_messages"]
                ],
            })
        print(json.dumps(serializable, ensure_ascii=False, indent=2))
        return

    print("=" * 60)
    print(f"检索关键词: '{args.query}' (找到 {len(results)} 条命中)")
    print("=" * 60)
    for idx, r in enumerate(results, 1):
        c_name = r["contact_display_name"]
        print(f"--- [命中 #{idx}] 联系人: {c_name} ---")
        for m in r["context_messages"]:
            t = m["time_str"]
            s = m["sender_name"]
            c = m["content"]
            is_match = (m["local_id"] == r["match_message"]["local_id"])
            prefix = ">> " if is_match else "   "
            if len(c) > 120 and not is_match:
                c = c[:115] + "..."
            print(f"{prefix}[{t}] {s}: {c}")
    print("=" * 60)


def handle_analyze(args: argparse.Namespace) -> None:
    service = ChatExportService(db_dir=args.db_dir)
    res = service.analyze_relationship(
        contact=args.contact,
        since=args.since,
        until=args.until,
    )

    if args.output:
        out_path = Path(args.output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(res, handle, ensure_ascii=False, indent=2)
        print(f"[完成] 指标报表已保存至: {out_path}")

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    summary = res["summary"]
    balance = res["balance"]
    rhythm = res["response_rhythm"]
    inflections = res["inflection_points"]

    lat_all = rhythm["latency_median_all_seconds"]
    lat_day = rhythm["latency_median_daytime_seconds"]
    lat_night = rhythm["latency_median_night_seconds"]
    bursts = rhythm["chasing_bursts_over_30min"]
    streaks = rhythm["max_consecutive_messages"]

    print("=" * 66)
    print(
        f"关系动力学体检看板: {summary['contact_name']} "
        f"(活跃 {summary['active_days']}/{summary['total_calendar_days']} 天, "
        f"消息 {summary['total_messages']:,} 条)"
    )
    print("=" * 66)
    print("【容量与平衡 (Volume & Asymmetry)】")
    print(
        f"  • 消息总数比 (我 : 对方): {balance['user_messages']:,} : {balance['target_messages']:,} "
        f"({balance['user_msg_percent']} : {balance['target_msg_percent']})"
    )
    print(
        f"  • 字符总量比 (我 : 对方): {balance['user_total_chars']:,} : {balance['target_total_chars']:,} "
        f"({balance['char_ratio_user_to_target']:.2f} : 1)"
    )
    print(
        f"  • 单条平均字符: 我 {balance['user_avg_chars_per_msg']:.1f} 字, "
        f"对方 {balance['target_avg_chars_per_msg']:.1f} 字"
    )
    print()
    print("【节奏与响应延迟 (Latency & Rhythm)】")
    print(f"  • 全天响应延迟中位数: 我 {lat_all['user']}s, 对方 {lat_all['target']}s")
    print(f"  • 日间工作时段 (09-18h): 我 {lat_day['user']}s, 对方 {lat_day['target']}s")
    print(f"  • 夜间空闲时段 (18-09h): 我 {lat_night['user']}s, 对方 {lat_night['target']}s")
    print(
        f"  • >30min 静默后追发次数: 我 {bursts['user']} 次, 对方 {bursts['target']} 次 "
        f"(追发比 {bursts['ratio_user_to_target']:.1f} : 1)"
    )
    print(f"  • 单次最大连续追发: 我 {streaks['user']} 条, 对方 {streaks['target']} 条")
    print()
    print("【相变与拐点探测 (Phase Transitions)】")
    if not inflections:
        print("  • 未探测到显著相变拐点 (关系平稳)")
    else:
        for inf in inflections:
            print(
                f"  • {inf['week']} [{inf['type']}]: 周消息量从 {inf['prev_week_msgs']} "
                f"跌至 {inf['curr_week_msgs']} ({inf['drop_percentage']})"
            )
    print("=" * 66)


def handle_rank(args: argparse.Namespace) -> None:
    service = ChatExportService(db_dir=args.db_dir)
    rankings = service.rank_top_contacts(limit=args.limit)

    if args.json:
        print(json.dumps(rankings, ensure_ascii=False, indent=2))
        return

    print("=" * 66)
    print(f"微信私聊联系人消息总数排行榜 Top {len(rankings)} (已过滤群聊与公众号)")
    print("=" * 66)
    print(f"{'排名':<4} {'联系人':<18} {'微信 ID':<26} {'总消息数':>10}")
    print("-" * 66)
    for idx, r in enumerate(rankings, 1):
        name = r["display_name"]
        if len(name) > 16:
            name = name[:15] + "…"
        print(f"#{idx:<3} {name:<18} {r['username']:<26} {r['total_messages']:>10,}")
    print("=" * 66)


def handle_sns(args: argparse.Namespace) -> None:
    service = SnsExportService(db_dir=args.db_dir)
    service.export(
        target=args.contact,
        export_all=args.all,
        start_date=args.since,
        end_date=args.until,
        output_dir=args.output_dir,
        output_name=args.out_name,
        target_name_override=args.target_name,
        download_media=args.download_media,
    )


def handle_media(args: argparse.Namespace) -> None:
    try:
        from im_forensics.wechat.media.image_export import ImageExportService
    except ImportError:
        from media.image_export import ImageExportService

    service = ImageExportService(
        db_dir=args.db_dir, attach_root=args.attach_root, ffmpeg_path=args.ffmpeg
    )
    prefer = tuple(x.strip() for x in args.prefer.split(",") if x.strip())
    res = service.export(
        contact=args.contact,
        out_dir=args.output_dir,
        since=args.since,
        until=args.until,
        prefer=prefer,
    )

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    print("=" * 66)
    print(f"图片导出: {res['contact']} ({res['wxid']})")
    print("=" * 66)
    print(f"  密钥    : {res['key']}")
    print(f"  图片消息: {res['total']} 条，已导出 {res['exported']} 张")
    by = res["by_quality"]
    print(f"  清晰度  : 原图 {by['hd']} / 中图 {by['mid']} / 缩略图 {by['thumb']} / 无本地缓存 {by['none']}")
    print(f"  输出目录: {args.output_dir}")
    print("-" * 66)
    for m in res["messages"]:
        flag = m["quality"] if m["output_file"] else "缺失"
        size = f"{m['output_size'] / 1024:.0f}KB" if m["output_size"] else m["note"]
        print(f"  [{m['time']}] {flag:<5} {size}")
    print("=" * 66)


def handle_voice(args: argparse.Namespace) -> None:
    try:
        from im_forensics.wechat.media.voice_export import VoiceExportService
    except ImportError:
        from media.voice_export import VoiceExportService

    service = VoiceExportService(db_dir=args.db_dir)
    res = service.export(
        contact=args.contact,
        out_dir=args.output_dir,
        since=args.since,
        until=args.until,
        fmt=args.fmt,
    )

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    print("=" * 66)
    print(f"语音导出: {res['contact']} ({res['peer']})")
    print("=" * 66)
    print(f"  格式    : {res['format']}")
    print(f"  语音消息: {res['total']} 条，已导出 {res['exported']} 条")
    if res["failed"] or res["skipped"]:
        print(f"  失败    : {res['failed']} 条，跳过 {res['skipped']} 条")
    print(f"  输出目录: {res['output_dir']}")
    print("-" * 66)
    for m in res["messages"]:
        flag = f"{m['duration']}s" if m["output_file"] else "缺失"
        detail = f"{m['size'] / 1024:.0f}KB" if not m["note"] else m["note"]
        print(f"  [{m['time']}] {flag:<6} {detail}")
    print("=" * 66)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    handlers = {
        "doctor": handle_doctor,
        "export": handle_export,
        "chat": handle_export,
        "recent": handle_recent,
        "search": handle_search,
        "analyze": handle_analyze,
        "rank": handle_rank,
        "sns": handle_sns,
        "media": handle_media,
        "voice": handle_voice,
    }
    handler = handlers.get(args.subcommand)
    if handler is None:
        parser.print_help()
        return
    try:
        handler(args)
    except (DatabaseError, OSError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
