"""命令行入口：init / check / status / append / verify / seal / raw-list。"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from . import config, db

# pythonw / 无控制台启动时 sys.stdout / sys.stderr 是 None，任何 print 都会抛
# AttributeError；窗口版看不到报错，只表现为“闪一下就没了”。这里统一兜住。
if sys.stdout is None or sys.stderr is None:  # pragma: no cover
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def cmd_init(_args: argparse.Namespace) -> int:
    config.ensure_dirs()
    print(config.describe())
    con = db.connect(create=True)  # 建库是这条命令的职责
    try:
        applied = db.apply_migrations(con)
        if not applied:
            print("  迁移：无（已是最新）")
        print(f"  当前 schema 版本：v{db.current_version(con)}")
        print(f"  完整性：{db.integrity_check(con)}")
        print(f"  表数量：{len(db.table_counts(con))}")
    finally:
        con.close()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import doctor

    return doctor.run(net=args.net)


def cmd_check(_args: argparse.Namespace) -> int:
    if not config.DB.exists():
        print(f"数据库不存在：{config.DB}（先跑 init）")
        return 2
    con = db.connect(readonly=True)
    try:
        ok = True
        integrity = db.integrity_check(con)
        print(f"完整性      : {integrity}")
        ok &= integrity == "ok"
        fk = db.foreign_key_violations(con)
        print(f"外键违规    : {len(fk)}")
        ok &= len(fk) == 0
        ver = db.current_version(con)
        print(f"schema 版本 : v{ver}")
        ok &= ver > 0
        size = config.DB.stat().st_size
        wal = db.wal_size()
        print(f"库大小      : {size/1024/1024:.1f} MB，WAL {wal/1024/1024:.1f} MB")
        counts = db.table_counts(con)
        print(f"表：{len(counts)} 张，行数合计 {sum(counts.values())}")
        return 0 if ok else 1
    finally:
        con.close()


def cmd_status(_args: argparse.Namespace) -> int:
    print(config.describe())
    if config.DB.exists():
        con = db.connect(readonly=True)
        try:
            print(f"  schema v{db.current_version(con)}")
            counts = db.table_counts(con)
            for k in ("sessions", "raw_files", "episodes", "observations", "facts", "relations"):
                if k in counts:
                    print(f"  {k:<14} {counts[k]}")
        finally:
            con.close()
    return 0


def cmd_append(args: argparse.Namespace) -> int:
    from .raw import RawStore

    store = RawStore()
    r = store.append(
        session_id=args.session,
        session_name=args.name,
        turn=args.turn,
        speaker=args.speaker,
        content=args.text,
        model=args.model,
        date_str=args.date,
        summary=args.summary,
    )
    if r.get("skipped"):
        print(f"跳过：{r['reason']}")
    else:
        print(f"已写入 {Path(r['path']).name} · turn {r['turn']} · sha {r['sha'][:12]}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from .raw import RawStore

    store = RawStore()
    files = [Path(args.file)] if args.file else store.list_files()
    if not files:
        print("没有原料文件")
        return 0
    bad = 0
    for f in files:
        ok, errors = store.verify(f)
        if ok:
            print(f"  [OK]   {f.name}")
        else:
            bad += 1
            print(f"  [FAIL] {f.name}")
            for e in errors[:5]:
                print(f"         {e}")
    return 0 if bad == 0 else 1


def cmd_seal(args: argparse.Namespace) -> int:
    from datetime import datetime

    from .raw import RawStore

    store = RawStore()
    if args.file:
        files = [Path(args.file)]
    else:
        # D06 过零点封存：只封存今天以前的；今天的还开着，不然凌晨之后写不进去
        today = datetime.now().strftime("%Y-%m-%d")
        files = [f for f in store.list_files() if f.name[:10] < today]
        if not files:
            print("没有需要封存的文件（今天的还开着）")
            return 0
    for f in files:
        r = store.seal(f)
        print(f"  已封存 {f.name} · 文件 sha256 {r['file_sha256'][:16]}…")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    from . import collect

    r = collect.collect(
        session_id=args.session,
        session_name=args.name,
        turn=args.turn,
        speaker=args.speaker,
        content=args.text,
        model=args.model,
        produced_at=args.at,
    )
    env = r["envelope"]
    print(f"已采集 · turn {env['turn']} · hash {env['content_hash'][:12]}")
    p = r["pushed"]
    if p.get("ok"):
        print(f"推送成功：接受 {p['accepted']}，重复 {p['duplicate']}，待传 {p['pending']}")
    else:
        print(f"推送失败（已存本地，稍后重试）：{p.get('error')} · 待传 {p.get('pending')}")
    return 0


def cmd_push(_args: argparse.Namespace) -> int:
    from .collect import push_pending

    r = push_pending()
    if r.get("ok"):
        print(f"推送完成：发送 {r['sent']}，接受 {r['accepted']}，重复 {r['duplicate']}，待传 {r['pending']}")
        return 0
    print(f"推送失败：{r.get('error')} · 待传 {r.get('pending')}")
    return 1


def cmd_drain(args: argparse.Namespace) -> int:
    from .collect import drain

    stats = drain(limit=args.limit)
    print(
        f"入库 {stats['drained']} 条，跳过 {stats['skipped']}，失败 {stats['failed']}，"
        f"中转站剩余 {stats['pending_after']}"
    )
    for owner, st in (stats.get("by_owner") or {}).items():
        print(
            f"  {owner}: 入库 {st['drained']}，跳过 {st['skipped']}，失败 {st['failed']}，剩余 {st['pending_after']}"
        )
    return 0


def cmd_relay_status(_args: argparse.Namespace) -> int:
    import json

    from . import collect, config

    print(json.dumps({o: collect.relay_status(o) for o in config.OWNERS}, ensure_ascii=False, indent=2))
    return 0


def cmd_machine(args: argparse.Namespace) -> int:
    import json
    import sys

    from . import machines

    if getattr(args, "issue", None):
        r = machines.issue_device_token(args.issue, getattr(args, "id", None), getattr(args, "role", None) or "collector")
        print(json.dumps(r, ensure_ascii=False, indent=2))
        print("注意：令牌明文只显示这一次，库里只存哈希。", file=sys.stderr)
        return 0
    if getattr(args, "list", False):
        print(json.dumps(machines.list_devices(), ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "revoke", None):
        ok = machines.revoke_device_token(args.revoke)
        print("已撤销" if ok else "没找到该设备")
        return 0 if ok else 1
    m = machines.register()
    print(json.dumps(m, ensure_ascii=False, indent=2))
    return 0


def cmd_slice(args: argparse.Namespace) -> int:
    from .slice import slice_all

    r = slice_all(version=args.version, redo=args.redo, include_refined=getattr(args, 'include_refined', False))
    print(f"扫描 {r['files']} 个文件 → 新建情节 {r['created']}，跳过 {r['skipped']}")
    return 0


def cmd_episodes(args: argparse.Namespace) -> int:
    from .slice import list_episodes

    eps = list_episodes(limit=args.limit)
    if not eps:
        print("还没有情节（先跑 slice）")
        return 0
    for e in eps:
        print(f"  [{e['date']}] turn {e['start_turn']}-{e['end_turn']} · {e['topic']} · 权重 {e['weight']}")
    return 0


def cmd_derive(args: argparse.Namespace) -> int:
    from .derive import derive_all

    r = derive_all(limit=args.limit, apply=args.apply)
    if not args.apply:
        for res in r["results"]:
            print(f"\n--- 情节 {res['episode'][:12]}（{res.get('chars', 0)} 字符 prompt）---")
            print(res.get("prompt", ""))
        print(f"\n[只读] 跑 {r['episodes']} 条，未调用 LLM。加 --apply 才真跑。")
        return 0
    print(
        f"情节 {r['episodes']}（跳过已覆盖 {r['skipped_covered']}）· "
        f"新观察 {r['inserted']} · 跳过 {r['skipped']} · 失败 {r['failed']}"
    )
    for res in r["results"]:
        if "error" in res:
            print(f"  [失败] {res['episode'][:12]}: {res['error']}")
        else:
            for o in res.get("observations", []):
                print(f"  [{o.get('confidence')}] {o.get('statement')}")
                if o.get("quote"):
                    print(f"        原话：{o.get('quote')}")
    return 0


def cmd_observations(args: argparse.Namespace) -> int:
    from .derive import list_observations

    obs = list_observations(limit=args.limit)
    if not obs:
        print("还没有观察（先跑 derive --apply）")
        return 0
    for o in obs:
        print(f"  [{o['confidence']:.2f}] {o['statement']}")
    return 0


def cmd_recall(args: argparse.Namespace) -> int:
    from .recall import search

    r = search(args.q, limit=args.limit)
    if not r["results"]:
        print(f"没找到：{r['query']}（{r['hint']}）")
    for h in r["results"]:
        print(f"  [{h['kind']}] {h['score']:.2f}  {h['title']}")
        if h["snippet"]:
            print(f"      …{h['snippet']}…")
        tr = h["trace"]
        if tr.get("date"):
            print(f"      出处：{tr['date']} · 第 {tr['turns'][0]}–{tr['turns'][1]} 轮")
    print(f"\n用了 {r['diag']['routes_used']} ｜ 降级 {r['diag']['routes_degraded']}")
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    """把备份库数据回灌进主库（v2 5.2 三条规则：T0 边界 / 冲突并列 / 回灌期间锁写）。"""
    import time

    from . import config as cfg
    from . import db, security

    if not security.has_switch():
        print("还没设置切换口令")
        return 1
    if not security.check_switch(args.passphrase):
        print("切换口令不正确")
        return 1
    if cfg.db_mode() == "backup":
        print("当前还在备份库模式，先切回主机：palace switch --to master --passphrase <口令>")
        return 1
    if not cfg.BACKUP_DB.exists():
        print("没有备份库，无需回灌")
        return 0

    main = db.connect(cfg.DB)
    lock = cfg.DATA / "backfill.lock"
    stats: dict = {}
    try:
        row = main.execute(
            "SELECT id, switched_at FROM backup_sessions WHERE restored_at IS NULL ORDER BY switched_at DESC LIMIT 1"
        ).fetchone()
        if not row:
            print("没有待回灌的切换记录（先 switch --to backup，再切回主机）")
            return 1
        t0, session_id = int(row["switched_at"]), row["id"]
        print(f"回灌边界 T0={t0}（session={session_id}）")

        lock.write_text(str(time.time()), encoding="utf-8")
        try:
            main.execute("ATTACH DATABASE ? AS bak", (str(cfg.BACKUP_DB),))

            def count(table: str) -> int:
                return main.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

            # ① 无冲突的新卡（T0 之后新建的）
            before = count("cards")
            if not args.dry_run:
                main.execute("INSERT OR IGNORE INTO cards SELECT * FROM bak.cards WHERE created_at > ?", (t0,))
            stats["cards(T0后)"] = count("cards") - before if args.dry_run else count("cards") - before

            # ② 冲突：同 id 但内容不同（备份库在 T0 后改过）→ 并列保留，标 dup_of（D19 不覆盖）
            conflict_ids = [
                r[0]
                for r in main.execute(
                    """SELECT b.id FROM bak.cards b JOIN main.cards m ON m.id=b.id
                       WHERE (b.created_at > ? OR b.updated_at > ?)
                         AND (COALESCE(m.title,'') != COALESCE(b.title,'')
                           OR COALESCE(m.body,'') != COALESCE(b.body,''))""",
                    (t0, t0),
                ).fetchall()
            ]
            stats["conflicts(可疑)"] = len(conflict_ids)
            if conflict_ids and args.dry_run:
                # 冲突预览（v2 九·1：灌之前先给你看是哪些）
                print(f"  冲突明细（{len(conflict_ids)} 条，主库 / 备份库 内容不同）：")
                for cid in conflict_ids[:20]:
                    m = main.execute("SELECT title FROM main.cards WHERE id=?", (cid,)).fetchone()
                    b = main.execute("SELECT title FROM bak.cards WHERE id=?", (cid,)).fetchone()
                    print(f"    {cid[:18]:20} 主库:{(m['title'] if m else '?')[:24]:26} 备份:{(b['title'] if b else '?')[:24]}")
                if len(conflict_ids) > 20:
                    print(f"    …还有 {len(conflict_ids) - 20} 条")
                print("  确认要灌就加 --apply（去掉 --dry-run 再跑一次）")
            if conflict_ids and not args.dry_run:
                cols = [r[1] for r in main.execute("PRAGMA main.table_info(cards)")]
                kept = 0
                for cid in conflict_ids:
                    r = main.execute("SELECT * FROM bak.cards WHERE id=?", (cid,)).fetchone()
                    d = dict(zip(cols, r))
                    d["id"] = "dup_" + cid + "_" + str(int(time.time()))
                    d["dup_of"] = cid
                    try:
                        main.execute(
                            f"INSERT INTO cards({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                            tuple(d[c] for c in cols),
                        )
                        kept += 1
                    except Exception:
                        pass
                stats["conflicts(并列保留)"] = kept

            # ③ 其他表：T0 之后
            for table in ("episodes", "observations", "facts", "relations", "card_links", "day_notes"):
                before = count(table)
                if not args.dry_run:
                    main.execute(f"INSERT OR IGNORE INTO {table} SELECT * FROM bak.{table} WHERE created_at > ?", (t0,))
                stats[table] = count(table) - before

            # ④ 原料按日期（T0 当天及以后）
            t0_date = time.strftime("%Y-%m-%d", time.localtime(t0))
            before = count("raw_files")
            if not args.dry_run:
                main.execute("INSERT OR IGNORE INTO raw_files SELECT * FROM bak.raw_files WHERE date >= ?", (t0_date,))
            stats["raw_files"] = count("raw_files") - before

            # ⑤ 会话按最后活动
            before = count("sessions")
            if not args.dry_run:
                main.execute("INSERT OR IGNORE INTO sessions SELECT * FROM bak.sessions WHERE last_at > ?", (t0,))
            stats["sessions"] = count("sessions") - before

            if not args.dry_run:
                now = int(time.time())
                main.execute("UPDATE backup_sessions SET restored_at=? WHERE id=?", (now, session_id))
                main.execute(
                    "INSERT INTO audit_log(actor,action,target,result,at) VALUES (?,?,?,?,?)",
                    ("backfill", "backfill", cfg.BACKUP_DB.name, f"T0={t0} {stats}"[:280], now),
                )
                main.commit()
            main.execute("DETACH DATABASE bak")
        finally:
            lock.unlink(missing_ok=True)
    finally:
        main.close()

    for k, v in stats.items():
        print(f"  {k:20} {v}")
    if args.dry_run:
        print("（dry-run，没有写库）")
        return 0
    # 回灌完成：备份库转只读快照，移入 iterations/
    it = cfg.DATA / "iterations"
    it.mkdir(parents=True, exist_ok=True)
    dst = it / f"backfill-{time.strftime('%Y%m%d-%H%M%S')}.db"
    try:
        cfg.BACKUP_DB.replace(dst)
        print(f"备份库已转为只读快照：{dst}")
    except OSError as e:
        print(f"备份库转移失败（数据已回灌）：{e}")
    return 0


def cmd_brief(args: argparse.Namespace) -> int:
    """会话启动摘要：上次到哪了、最近发生了什么、对人有什么认识、什么没结。

    给 DSH 插件在 agent/created 时调用，注入到上下文里（A 档无感注入）。
    """
    import json
    import time

    from . import config, db

    con = db.connect(readonly=True)
    try:
        now = int(time.time())
        days = int(getattr(args, "days", 7) or 7)
        since = now - days * 86400
        rows = con.execute(
            "SELECT title, interpretation, happened_from FROM cards "
            "WHERE kind='event' AND status='current' AND happened_from >= ? "
            "ORDER BY happened_from DESC LIMIT 30",
            (since,),
        ).fetchall()
        rels = con.execute(
            "SELECT title, interpretation FROM cards WHERE kind='relation' AND status='current' LIMIT 6"
        ).fetchall()
        notes = con.execute(
            "SELECT date, body, open_loops FROM day_notes ORDER BY date DESC LIMIT 3"
        ).fetchall()
        total = con.execute("SELECT COUNT(*) FROM cards WHERE status='current'").fetchone()[0]
        today = con.execute("SELECT COUNT(*) FROM cards WHERE created_at >= ?", (now - 86400,)).fetchone()[0]
    finally:
        con.close()

    payload = {
        "ok": True,
        "generated_at": now,
        "days": days,
        "cards_total": total,
        "added_last_24h": today,
        "recent_events": [
            {
                "title": r["title"],
                "interpretation": (r["interpretation"] or "")[:200],
                "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["happened_from"])) if r["happened_from"] else "",
            }
            for r in rows
        ],
        "relations": [{"title": r["title"], "interpretation": (r["interpretation"] or "")[:200]} for r in rels],
        "day_notes": [
            {"date": n["date"], "open_loops": n["open_loops"] or "", "body": (n["body"] or "")[:300]}
            for n in notes
        ],
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    # 纯文本：直接拼给模型看的
    lines = [f"【记忆摘要 · {time.strftime('%Y-%m-%d %H:%M')}】库 {total} 张卡，24h 内新增 {today} 张"]
    if payload["recent_events"]:
        lines.append("\n最近几天发生的事：")
        for e in payload["recent_events"][:12]:
            lines.append(f"- {e['time'][:10]} {e['title']}" + (f"｜{e['interpretation']}" if e["interpretation"] else ""))
    if payload["relations"]:
        lines.append("\n对重要的人目前的认识：")
        for r in payload["relations"]:
            lines.append(f"- {r['title']}" + (f"：{r['interpretation']}" if r["interpretation"] else ""))
    loops = [n["open_loops"] for n in payload["day_notes"] if n["open_loops"]]
    if loops:
        lines.append("\n没结的事：")
        lines.extend(f"- {x[:160]}" for x in loops)
    print("\n".join(lines))
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    import shutil
    import sqlite3
    import time
    import uuid

    from . import config as cfg
    from . import db, machines, security

    if not security.has_switch():
        print("还没设置切换口令：python -m palace.cli switch --set-pass <口令>")
        return 1
    locked = security.switch_locked_seconds()
    if locked > 0:
        print(f"切换口令已锁定，{locked} 秒后再试")
        return 1
    if not security.check_switch(args.passphrase):
        security.record_switch_fail()
        if security.switch_locked_seconds() > 0:
            print(f"切换口令不正确，已锁定 {security.LOCK_SECONDS} 秒")
        else:
            d = security._fails_load()
            left = security.MAX_FAILS - int(d.get("count", 0))
            print(f"切换口令不正确（还可试 {left} 次）")
        return 1
    security.clear_switch_fails()

    m = machines.local_machine()
    con = db.connect()
    now = int(time.time())
    try:
        if args.to == "backup":
            sid = uuid.uuid4().hex[:12]
            con.execute(
                "INSERT INTO backup_sessions(id,switched_at,reason,mode) VALUES (?,?,?,'backup')",
                (sid, now, args.reason or "手动切换"),
            )
            con.execute("UPDATE machines SET role='backup' WHERE id=?", (m["id"],))
            con.commit()
            # 建备份库：用 SQLite 在线备份（WAL 下 copy 文件不安全）
            if not cfg.BACKUP_DB.exists():
                src = db.connect(cfg.DB, readonly=True)
                dst = sqlite3.connect(str(cfg.BACKUP_DB))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            cfg.MODE_FILE.write_text("backup", encoding="utf-8")
            m["role"] = "backup"
            machines._machine_path().write_text(__import__("json").dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已切到备份库模式：T0={now}，session={sid}")
            print(f"  备份库：{cfg.BACKUP_DB}")
        else:
            row = con.execute(
                "SELECT id FROM backup_sessions WHERE restored_at IS NULL ORDER BY switched_at DESC LIMIT 1"
            ).fetchone()
            if row:
                con.execute("UPDATE backup_sessions SET restored_at=? WHERE id=?", (now, row["id"]))
            con.execute("UPDATE machines SET role='master' WHERE id=?", (m["id"],))
            con.commit()
            cfg.MODE_FILE.write_text("master", encoding="utf-8")
            m["role"] = "master"
            machines._machine_path().write_text(__import__("json").dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已切回主机模式，restored_at={now}")
            if cfg.BACKUP_DB.exists():
                print(f"  备份库数据还没回灌：{cfg.BACKUP_DB}")
                print("  跑 python -m palace.cli backfill --passphrase <切换口令>")
            elif row:
                print(f"  回灌 session={row['id']}（待回灌）")
    finally:
        con.close()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    import json

    from . import search_v3

    r = search_v3.search(args.q, limit=args.limit, fast=getattr(args, "fast", False))
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_embed(args: argparse.Namespace) -> int:
    from . import embed

    if args.stats:
        import json

        print(json.dumps(embed.stats(), ensure_ascii=False, indent=2))
        return 0
    r = embed.backfill(limit=args.limit, force=args.force)
    print(f"嵌入完成：情节 {r['episode']}，观察 {r['observation']}，失败 {r['failed']}")
    if getattr(args, "with_cards", False):
        from . import embedcards

        c = embedcards.run(limit=args.limit, force=args.force)
        print(f"卡片向量：写 {c['done']}，失败 {c['failed']}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    import json

    from . import importer

    if args.action == "stage":
        from . import stage as stager

        s = stager.stage(Path(args.source) if args.source else None, limit=args.limit)
        print(stager.render_stage_report(s))
        return 0
    if args.action == "commit":
        from . import commit as committer

        r = committer.commit(apply=args.apply, limit=args.limit)
        print(committer.render(r))
        return 0
    if args.action != "scan":
        print(f"暂不支持：{args.action}")
        return 2
    r = importer.scan(Path(args.source) if args.source else None)
    paths = importer.write_report(r)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(importer.render_markdown(r))
    print(f"\n报告已写入：\n  {paths['md']}\n  {paths['json']}")
    return 0


def cmd_facts(args: argparse.Namespace) -> int:
    import json

    from . import facts

    if args.list:
        rows = facts.list_facts(limit=args.limit)
        if not rows:
            print("还没有事实（先跑 palace facts --apply）")
            return 0
        for r in rows:
            print(f"  [{r['confidence']:.2f}] {r['statement']}")
        return 0
    r = facts.build_facts(apply=args.apply)
    if not args.apply:
        print(
            f"观察 {r['observations']} 条 → {r['groups']} 组；可升为事实 "
            f"{r['facts']} 条（已有 {r['existing']}）"
        )
        for f in r.get("samples", []):
            print(f"  [{f['confidence']}] {f['statement'][:60]} ← {len(f['sources'])} 条观察 / {len(f['episodes'])} 个情节")
        print("\n[只读] 加 --apply 才写库")
        return 0
    print(f"事实入库：新增 {r['facts']} 条")
    return 0


def cmd_dedupe(args: argparse.Namespace) -> int:
    from . import dedupe

    if args.kind in ("observations", "both"):
        r = dedupe.dedupe_observations(threshold=args.threshold, apply=args.apply)
        print(
            f"观察：当前 {r['current']} 条 → {r['clusters']} 组可合并（涉及 {r['members']} 条），"
            f"其余 {r['kept_distinct']} 条独立"
        )
        for s in r.get("samples", []):
            print(f"  [{s['count']} 条 / {s['episodes']} 情节] {s['statement']}")
        if not args.apply:
            print("  [只读] 加 --apply 才写库")
    if args.kind in ("facts", "both"):
        r = dedupe.build_facts_clustered(threshold=args.facts_threshold, apply=args.apply)
        print(f"事实：{r['facts']} 条（基于 {r['observations']} 条观察聚类）")
        for s in r.get("samples", []):
            print(f"  [{s['sources']} 条观察] {s['statement']}")
        if not args.apply:
            print("  [只读] 加 --apply 才写库")
    if getattr(args, "cards", False):
        r = dedupe.dedupe_cards(apply=args.apply)
        print(
            f"卡片：现行 {r['cards']} 张 → {r['groups']} 组近重复，"
            f"可折叠 {r['folded']} 张（同段 {r['same_seg']} 对 / 跨段 {r['cross_seg']} 对）"
        )
        for keep, drop in r.get("preview", [])[:8]:
            print(f"  留 {keep}")
            print(f"  折 {drop}")
        if not args.apply:
            print("  [只读] 加 --apply 才写库（被折的会记 dup_of，检索时自动跳到留存卡）")
    return 0


def cmd_relations(args: argparse.Namespace) -> int:
    from . import relations

    if args.list:
        rows = relations.list_relations(limit=args.limit, person=args.person)
        if not rows:
            print("还没有关系记忆（先跑 palace relations --apply）")
            return 0
        for r in rows:
            print(f"  [{r['level']} {r['confidence']:.2f}] ({r['person']}) {r['statement']}")
        return 0
    r = relations.build_relations(threshold=args.threshold, apply=args.apply)
    print(
        f"关于人的观察 {r['observations']} 条 → 关系 {r['relations']} 条"
        f"（结论 {r['conclusions']} / 印象 {r['impressions']}）"
    )
    for s in r.get("samples", []):
        print(f"  [{s['level']}] {s['statement']} ← {s['sources']} 条观察 / {s['episodes']} 情节")
    if not args.apply:
        print("  [只读] 加 --apply 才写库")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    from . import backup as bk

    if args.list:
        snaps = bk.list_snapshots()
        if not snaps:
            print("还没有备份（跑 palace backup）")
            return 0
        for s in snaps:
            c = s.get("counts", {})
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.get("created_at", 0)))
            mb = s.get("db", {}).get("compressed_size", 0) / 1024 / 1024
            print(f"  {s['name']:<18} {s.get('kind', '?'):<8} {when}  {mb:6.1f} MB  情节 {c.get('episodes', '?')} / 观察 {c.get('observations', '?')}")
        return 0

    if args.verify:
        r = bk.verify_snapshot(args.verify)
        print(f"快照 {r['snapshot']}：{'✅ 完好' if r['ok'] else '❌ 有问题'}（完整性 {r['integrity']}）")
        for p in r["problems"]:
            print("  - " + p)
        return 0 if r["ok"] else 1

    if args.restore:
        try:
            r = bk.restore_snapshot(args.restore, args.passphrase or "", allow_local=getattr(args, "local", False))
        except (PermissionError, RuntimeError) as e:
            print(f"恢复失败：{e}")
            return 2
        print(f"恢复完成：{r['snapshot']}（救援快照 {r['rescue']}）")
        print(f"  完整性 {r['integrity']}；计数 {r['counts']}")
        if r["bad_raw"]:
            print(f"  ⚠ 原料链异常：{r['bad_raw'][:3]}")
        return 0 if r["ok"] else 1

    r = bk.backup_now(full=args.full, note=args.note)
    print(f"备份完成：{r['snapshot']}")
    print(f"  数据库 {r['db_mb']} MB → 压缩后 {r['gz_mb']} MB；原料 {r['raw_files']} 个文件")
    print(f"  计数：{r['counts']}")
    if r["pruned"]:
        print(f"  清理旧快照：{r['pruned']}")
    if r["mirrored"]:
        print("  已镜像到外接备份目录")

    from . import health

    print()
    print(health.render(health.run_health(write=True)))
    return 0


def cmd_health(_args: argparse.Namespace) -> int:
    from . import health

    r = health.run_health(write=True)
    print(health.render(r))
    return 0 if r["ok"] else 1


def cmd_passphrase(args: argparse.Namespace) -> int:
    from . import security

    if getattr(args, "switch", False):
        if not args.set:
            print("已设置切换口令" if security.has_switch() else "还没有设置切换口令")
            return 0
        try:
            security.set_switch(args.value or "", force=args.force)
        except (ValueError, RuntimeError) as e:
            print(f"设置失败：{e}")
            return 1
        print("切换口令已设置")
        return 0
    if not args.set:
        print("已设置口令" if security.has_passphrase() else "还没有设置口令")
        return 0
    try:
        security.set_passphrase(args.value or "", force=args.force)
    except (ValueError, RuntimeError) as e:
        print(f"设置失败：{e}")
        return 2
    print("口令已设置（恢复操作会要求输入）")
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    print("本版已封存浏览器界面（agent-only 版）。需要看库请用 palace.cli status/recall，或取 sealed/palace/web.py 恢复。")
    return 0
    from .web import main as web_main  # noqa: F401  (已封存)

    return web_main(["--host", args.host, "--port", str(args.port)])


def cmd_raw_list(_args: argparse.Namespace) -> int:
    from .raw import RawStore

    store = RawStore()
    files = store.list_files()
    if not files:
        print("没有原料文件")
        return 0
    for f in files:
        entries = store.entries(f)
        ok, _ = store.verify(f)
        print(f"  {f.name:<44} {len(entries):>3} 条  {'链完好' if ok else '链损坏'}")
    return 0



def cmd_setup(args: argparse.Namespace) -> int:
    """一条命令把"装完能用"该做的都做了：建目录、建库、生口令、查 key、打印下一步。"""
    import json as _json
    import time as _time

    from . import security

    print("== 记忆宫殿 · 首次设置 ==")
    config.ensure_dirs()
    print(config.describe())

    con = db.connect(create=True)  # setup 就是来建库的
    try:
        applied = db.apply_migrations(con)
        print(f"  迁移：{applied if applied else '已是最新'}")
        print(f"  schema：v{db.current_version(con)}")
        print(f"  完整性：{db.integrity_check(con)}")
    finally:
        con.close()

    # 口令：没有才生成，已有就跳过（不覆盖用户设过的）
    notes = []
    if not security.has_passphrase():
        pwd = security.generate_password()
        security.set_passphrase(pwd)
        notes.append(f"恢复口令（恢复备份要用）: {pwd}")
    if not security.has_admin():
        pwd = security.generate_password()
        security.set_admin(pwd)
        notes.append(f"管理口令: {pwd}")
    if not security.has_switch():
        pwd = security.generate_password()
        security.set_switch(pwd)
        notes.append(f"切换口令: {pwd}")
    if notes:
        f = config.DATA / "first-run.txt"
        f.write_text(
            "记忆宫殿首次启动生成的口令（只显示这一次）：\n\n"
            + "\n".join(notes)
            + f"\n\n生成时间: {_time.strftime('%Y-%m-%d %H:%M:%S')}\n抄下来之后删掉本文件。\n",
            encoding="utf-8",
        )
        print(f"\n  已生成口令 → {f}")
        for n in notes:
            print("    " + n)
    else:
        print("\n  口令已存在，未改动")

    # key 检查：缺了要明说，不要让检索静默降级
    from . import embed as _emb
    from . import llm as _llm

    print("\n== 能力检查 ==")
    ok_llm, ok_emb = _llm.has_key(), _emb.has_key()
    print(f"  LLM key（提炼/成卡）: {'OK' if ok_llm else '缺失'}")
    if not ok_llm:
        print(f"    放这里：{_llm.KEY_FILE}")
        print("    或设环境变量 PALACE_LLM_KEY")
    print(f"  Embedding key（语义检索）: {'OK' if ok_emb else '缺失'}")
    if not ok_emb:
        print(f"    放这里：{_emb.KEY_FILE}")
        print("    或设环境变量 PALACE_EMBED_KEY")
        print("    没有也能用，但只走关键词检索，语义路会关掉")

    # 可选：注册定时任务
    if getattr(args, "schedule", False):
        print("\n== 注册每日任务 ==")
        print(cmd_schedule_daily({"_py": sys.executable}))

    print("\n== 下一步 ==")
    print("  1) 把本目录装进 DSH：agent 会得到 memory_recall / memory_status / memory_person")
    print("  2) 采集：不用管 —— 插件会把对话直接写进 data/collector-outbox/，")
    print("     `palace daily` 第一步会把它们落成原料（不需要中转站）")
    print(f"  3) 每日加工：{os.path.basename(sys.executable)} -m palace.cli daily")
    print("  4) 备份：python -m palace.cli backup --full")
    return 0


def cmd_quickstart(args: argparse.Namespace) -> int:
    if getattr(args, "gui", False):
        from . import quickstart_gui

        return quickstart_gui.main()
    from . import quickstart

    return quickstart.run(
        llm_provider=args.llm_provider,
        llm_key=args.llm_key,
        llm_model=args.llm_model,
        embed_mode=args.embed,
        embed_key=args.embed_key,
        embed_base=args.embed_base,
        embed_model=args.embed_model,
        home=args.home,
        assume_yes=args.yes,
        schedule=not args.no_schedule,
    )


def cmd_inbox(args: argparse.Namespace) -> int:
    from . import inbox

    return inbox.run(limit=args.limit)


def cmd_topics(args: argparse.Namespace) -> int:
    from . import topics

    return topics.run(apply=args.apply, only=args.topic)


def cmd_matters(args: argparse.Namespace) -> int:
    from . import matters

    return matters.run(
        apply=args.apply,
        reset=args.reset,
        threshold=args.th,
        min_cards=args.min_cards,
        max_cards=args.max_cards,
        limit=args.limit,
    )


def cmd_matters_daily(args: argparse.Namespace) -> int:
    from . import mattersdaily

    return mattersdaily.run(
        apply=args.apply,
        min_sim=args.min_sim,
        refresh=args.refresh,
        no_refresh=args.no_refresh,
    )


def cmd_redirects(args: argparse.Namespace) -> int:
    from . import redirects

    con = db.connect(readonly=True)
    try:
        s = redirects.stats(con)
        print("合并重定向体检")
        print(f"  卡片总数        : {s['cards']}")
        print(f"  有重定向的卡    : {s['redirects']}")
        print(f"  二级链(A→B→C)  : {s['chains']}")
        print(f"  走到现行卡      : {s['to_current']}")
        print(f"  尽头已退役      : {s['retired']}  （合理：作废了就该没有后继）")
        print(f"  尽头悬空        : {s['dangling']}")
        print(f"  尽头是旧版没指针: {s['stale']}  （该归置）")
        print(f"  环              : {s['cycle']}")
        print(f"  链太长          : {s['too_long']}")
        if args.show:
            rows = con.execute(
                "SELECT id, dup_of, status FROM cards WHERE dup_of IS NOT NULL LIMIT ?",
                (args.show,),
            ).fetchall()
            for r in rows:
                print(f"  {r['id']} -> {r['dup_of']}  (最终 {redirects.resolve(con, r['id'])})")
    finally:
        con.close()
    return 0


def cmd_people(args: argparse.Namespace) -> int:
    from . import persongraph

    return persongraph.run(apply=args.apply)


def cmd_cards(args: argparse.Namespace) -> int:
    from . import cards

    return cards.run(apply=args.apply, limit=args.limit, ignore_progress=args.all)


def cmd_daily(args: argparse.Namespace) -> int:
    """把每天的加工串成一条命令：切片 → 成卡 → 提炼 → 事实 → 去重 → 关系 → 向量。"""
    import subprocess as _sp
    import time as _time

    steps = [
        ("收件箱", ["inbox"]),
        ("切片", ["slice"]),
        ("成卡", ["cards", "--apply", "--limit", str(args.card_limit)]),
        ("提炼观察", ["derive", "--apply", "--limit", str(args.limit)]),
        ("事实", ["facts", "--apply"]),
        ("去重", ["dedupe", "--apply", "--cards"]),
        ("关系", ["relations", "--apply"]),
        ("向量", ["embed", "--limit", str(args.embed_limit), "--with-cards"]),
        ("主题卡", ["topics", "--apply"]),
        ("事项增量", ["matters-daily", "--apply"]),
        ("人物图", ["people", "--apply"]),
    ]
    log = config.LOGS / "daily.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    ok, failed = [], []
    print(f"== palace daily {_time.strftime('%Y-%m-%d %H:%M:%S')} ==")
    for name, argv in steps:
        t0 = _time.time()
        print(f"  {name} …", end="", flush=True)
        # 子进程固定 utf-8：Windows 默认 gbk，中文输出会解码崩
        _env = dict(os.environ, PYTHONIOENCODING="utf-8")
        r = _sp.run(
            [sys.executable, "-m", "palace.cli", *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_env,
        )
        dt = _time.time() - t0
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or [""]
        print(f" {'ok' if r.returncode == 0 else 'FAIL'}  {dt:.1f}s  {tail[0][:70]}")
        with log.open("a", encoding="utf-8") as f:
            f.write(f"{_time.strftime('%Y-%m-%d %H:%M:%S')} {name} rc={r.returncode} {dt:.1f}s {tail[0][:120]}\n")
        (ok if r.returncode == 0 else failed).append(name)
    print(f"\n完成：{len(ok)} 步成功" + (f"，{len(failed)} 步失败（{failed}）" if failed else ""))
    print(f"日志：{log}")
    return 0 if not failed else 1


def cmd_schedule_daily(args) -> str:
    """把 `palace daily` 注册成每日定时任务（Windows schtasks / Unix crontab）。"""
    import subprocess as _sp

    py = args.get("_py") if isinstance(args, dict) else sys.executable
    home = str(config.HOME)
    if os.name == "nt":
        # 先写一个启动脚本：任务里直接写 python 的话，环境变量带不进去，
        # 到点会跑在默认目录（甚至空库）上。把 PALACE_HOME 固定在脚本里最稳。
        launcher = Path(home) / "run-daily.cmd"
        try:
            launcher.write_text(
                "@echo off\r\n"
                "chcp 65001 >nul\r\n"
                f"set PALACE_HOME={home}\r\n"
                f"\"{py}\" -m palace.cli daily\r\n",
                encoding="utf-8",
            )
        except OSError as e:
            return f"  写启动脚本失败：{e}"
        # 任务名不用 PalaceDaily，避免覆盖用户已经存在的旧任务
        r = _sp.run(
            [
                "schtasks", "/create", "/tn", "PalaceMemoryDaily",
                "/tr", f'"{launcher}"',
                "/sc", "daily", "/st", "03:00", "/f",
            ],
            capture_output=True,
            text=True,
        )
        return (
            f"  Windows 计划任务 PalaceMemoryDaily 每天 03:00："
            f"{'成功' if r.returncode == 0 else '失败 ' + (r.stderr or r.stdout or '')[:160]}\n"
            f"  启动脚本：{launcher}（里面已经写好 PALACE_HOME）"
        )
    line = f'0 3 * * * PALACE_HOME={home} "{py}" -m palace.cli daily'
    return (
        "  把下面这行加进 crontab（crontab -e）：\n"
        f"    {line}"
    )


def main(argv: list[str] | None = None) -> int:
    # 明确告诉低版本用户要做什么，而不是让他们看语法错误
    if sys.version_info < (3, 10):
        print(
            f"记忆宫殿需要 Python 3.10 或更新版本，当前是 {sys.version.split()[0]}。\n"
            "  Windows: https://www.python.org/downloads/windows/（安装时勾选 Add Python to PATH）\n"
            "  macOS/Linux: 用 pyenv 或系统包管理器装 3.10+",
            file=sys.stderr,
        )
        return 2

    ap = argparse.ArgumentParser(prog="palace", description="记忆宫殿")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="建库建表").set_defaults(fn=cmd_init)
    p = sub.add_parser("doctor", help="环境体检：Python / SQLite / 目录 / key / 定时任务")
    p.add_argument("--net", action="store_true", help="顺便测一下模型和向量服务能不能连上")
    p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("setup", help="首次设置：建库 + 生口令 + 查 key")
    p.add_argument("--schedule", action="store_true", help="顺便注册每日定时任务")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("quickstart", help="小白向导：只问三样（模型 key / 向量 / 存放目录）")
    p.add_argument("--llm-provider", default=None, help="模型厂家预设，如 deepseek/qwen/zhipu")
    p.add_argument("--llm-key", default=None, help="精炼模型 key")
    p.add_argument("--llm-model", default=None, help="模型名（默认用预设里的）")
    p.add_argument("--embed", default=None,
                   help="向量方式：siliconflow/qwen/zhipu/local/skip")
    p.add_argument("--embed-key", default=None)
    p.add_argument("--embed-base", default=None, help="本地/自建向量的地址")
    p.add_argument("--embed-model", default=None)
    p.add_argument("--home", default=None, help="记忆库目录（默认 ~/.dsh/palace）")
    p.add_argument("--yes", action="store_true", help="不追问，直接装")
    p.add_argument("--no-schedule", action="store_true", help="不注册每日定时任务")
    p.add_argument("--gui", action="store_true", help="打开窗口版安装向导（需要图形界面）")
    p.set_defaults(fn=cmd_quickstart)

    p = sub.add_parser("inbox", help="把采集插件写的本子落成原料（同机直写模式）")
    p.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    p.set_defaults(fn=cmd_inbox)
    p = sub.add_parser("daily", help="每日加工一条龙")
    p.add_argument("--limit", type=int, default=200, help="提炼观察条数上限")
    p.add_argument("--card-limit", type=int, default=120, help="成卡处理情节数上限（防一次跑太多花钱）")
    p.add_argument("--embed-limit", type=int, default=2000, help="向量条数上限")
    p.set_defaults(fn=cmd_daily)
    sub.add_parser("check", help="自检").set_defaults(fn=cmd_check)
    sub.add_parser("status", help="看配置与规模").set_defaults(fn=cmd_status)

    p = sub.add_parser("append", help="追加一条原料")
    p.add_argument("--session", required=True, help="会话 ID")
    p.add_argument("--name", required=True, help="会话名")
    p.add_argument("--turn", type=int, required=True, help="轮次")
    p.add_argument("--speaker", required=True, help="user / assistant / system")
    p.add_argument("--text", required=True, help="内容")
    p.add_argument("--model", default=None, help="模型名（可选）")
    p.add_argument("--date", default=None, help="日期 YYYY-MM-DD（默认按时间）")
    p.add_argument("--summary", default="", help="会话摘要（可选）")
    p.set_defaults(fn=cmd_append)

    p = sub.add_parser("verify", help="校验哈希链")
    p.add_argument("--file", default=None, help="只校验某个文件")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("seal", help="封存原料文件")
    p.add_argument("--file", default=None, help="只封存某个文件")
    p.set_defaults(fn=cmd_seal)

    sub.add_parser("raw-list", help="列出原料文件").set_defaults(fn=cmd_raw_list)

    p = sub.add_parser("web", help="启动 WebUI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(fn=cmd_web)

    p = sub.add_parser("collect", help="采集一条原料并推送中转站")
    p.add_argument("--session", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--turn", type=int, required=True)
    p.add_argument("--speaker", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--model", default=None)
    p.add_argument("--at", type=int, default=None, help="产生时间（epoch）")
    p.set_defaults(fn=cmd_collect)

    sub.add_parser("push", help="把本地待传的原料推给中转站").set_defaults(fn=cmd_push)

    p = sub.add_parser("drain", help="主机：把中转站原料写入原料文件")
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(fn=cmd_drain)

    sub.add_parser("relay-status", help="看中转站状态").set_defaults(fn=cmd_relay_status)
    p = sub.add_parser("machine", help="看本机身份 / 管理设备令牌")
    p.add_argument("--issue", help="给某台设备发令牌（设备名）")
    p.add_argument("--id", help="指定 machine_id（不填则新生成）")
    p.add_argument("--role", default="collector", help="collector | master | backup")
    p.add_argument("--list", action="store_true", help="列出设备与令牌状态")
    p.add_argument("--revoke", help="撤销某台设备的令牌（machine_id）")
    p.set_defaults(fn=cmd_machine)

    p = sub.add_parser("slice", help="把原料切成情节")
    p.add_argument("--version", type=int, default=1, help="切分规则版本")
    p.add_argument("--redo", action="store_true", help="重切（旧版标 superseded）")
    p.set_defaults(fn=cmd_slice)

    p = sub.add_parser("episodes", help="列出情节")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(fn=cmd_episodes)

    p = sub.add_parser("cards", help="成卡：情节 → 事件卡（默认只读预览，要 LLM key）")
    p.add_argument("--apply", action="store_true", help="真的调 LLM 并写库")
    p.add_argument("--limit", type=int, default=0, help="最多处理多少个情节（0=全部未处理）")
    p.add_argument("--all", action="store_true", help="忽略进度文件，从头算（会重复花钱）")
    p.set_defaults(fn=cmd_cards)

    p = sub.add_parser("people", help="人物图：人和卡片/观察连边（默认只读预览）")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.set_defaults(fn=cmd_people)

    p = sub.add_parser("redirects", help="合并重定向体检：链、悬空、环")
    p.add_argument("--show", type=int, default=0, help="顺便打印前 N 条重定向")
    p.set_defaults(fn=cmd_redirects)

    p = sub.add_parser("topics", help="主题卡：按 data/topics.json 归纳话题脉络（默认只出计划）")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.add_argument("--topic", default=None, help="只做某一个主题")
    p.set_defaults(fn=cmd_topics)

    p = sub.add_parser("matters", help="事项卡：主题下把相近事件聚成「一件事」（默认只出计划）")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.add_argument("--reset", action="store_true", help="先删掉旧事项卡及其边再重建")
    p.add_argument("--th", type=float, default=0.72, help="聚类相似度阈值")
    p.add_argument("--min-cards", type=int, default=4, help="一组最少几张卡")
    p.add_argument("--max-cards", type=int, default=12, help="一组最多几张卡")
    p.add_argument("--limit", type=int, default=0, help="最多处理几组（0=全部）")
    p.set_defaults(fn=cmd_matters)

    p = sub.add_parser("matters-daily", help="事项增量：新卡认领 + 重写有变化的现状")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.add_argument("--min-sim", type=float, default=0.65, help="认领阈值")
    p.add_argument("--refresh", type=int, default=2, help="新增几张卡才重写现状")
    p.add_argument("--no-refresh", action="store_true", help="只认领，不改写现状（回填历史用）")
    p.set_defaults(fn=cmd_matters_daily)

    p = sub.add_parser("derive", help="从情节提炼观察（默认只读预览）")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--apply", action="store_true", help="真的调 LLM 并写库")
    p.set_defaults(fn=cmd_derive)

    p = sub.add_parser("observations", help="列出观察")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(fn=cmd_observations)

    p = sub.add_parser("facts", help="观察收敛成事实（默认只读预览）")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.add_argument("--list", action="store_true", help="列出已有事实")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(fn=cmd_facts)

    p = sub.add_parser("dedupe", help="向量聚类去重（观察/事实/卡片）")
    p.add_argument("--kind", choices=["observations", "facts", "both"], default="both")
    p.add_argument("--cards", action="store_true", help="顺便折叠近重复的事件卡（记 dup_of）")
    p.add_argument("--threshold", type=float, default=0.93, help="观察合并阈值")
    p.add_argument("--facts-threshold", type=float, default=0.90, help="事实聚类阈值")
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.set_defaults(fn=cmd_dedupe)

    p = sub.add_parser("relations", help="关系记忆：印象 → 结论")
    p.add_argument("--threshold", type=float, default=0.82)
    p.add_argument("--apply", action="store_true", help="真的写库")
    p.add_argument("--list", action="store_true", help="列出已有关系")
    p.add_argument("--person", default=None, help="只看某个人")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(fn=cmd_relations)

    p = sub.add_parser("backup", help="备份：快照/校验/恢复")
    p.add_argument("--full", action="store_true", help="全量备份（默认日常）")
    p.add_argument("--note", default="", help="备注")
    p.add_argument("--list", action="store_true", help="列出快照")
    p.add_argument("--verify", default=None, help="校验某个快照")
    p.add_argument("--restore", default=None, help="从某个快照恢复（需口令）")
    p.add_argument("--passphrase", default=None, help="恢复口令")
    p.add_argument("--local", action="store_true", help="本机恢复：跳过口令校验（口令丢了用它）")
    p.set_defaults(fn=cmd_backup)

    sub.add_parser("health", help="健康检查").set_defaults(fn=cmd_health)

    p = sub.add_parser("passphrase", help="设置/查看恢复口令")
    p.add_argument("--set", action="store_true")
    p.add_argument("--value", default=None)
    p.add_argument("--force", action="store_true", help="覆盖已有口令")
    p.add_argument("--switch", action="store_true", help="设置切换口令（主机↔备份库）")
    p.set_defaults(fn=cmd_passphrase)

    p = sub.add_parser("switch", help="切换角色（主机 / 备份库模式，需切换口令）")
    p.add_argument("--to", required=True, choices=["master", "backup"])
    p.add_argument("--passphrase", required=True, help="切换口令")
    p.add_argument("--reason", default="", help="切换原因（记进 backup_sessions）")
    p.set_defaults(fn=cmd_switch)

    p = sub.add_parser("brief", help="会话启动摘要（给插件注入用）")
    p.add_argument("--days", type=int, default=7, help="看最近几天")
    p.add_argument("--json", action="store_true", help="输出 JSON 而不是纯文本")
    p.set_defaults(fn=cmd_brief)

    p = sub.add_parser("backfill", help="备份库数据回灌主库（需切换口令）")
    p.add_argument("--passphrase", required=True, help="切换口令")
    p.add_argument("--dry-run", action="store_true", help="只看差多少，不写库")
    p.set_defaults(fn=cmd_backfill)

    p = sub.add_parser("recall", help="检索记忆")
    p.add_argument("--q", required=True, help="查询")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(fn=cmd_recall)

    p = sub.add_parser("search", help="v3 卡片检索（时间/关键词/人物）")
    p.add_argument("--q", required=True, help="查询")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--fast", action="store_true", help="跳过语义路（不调远程 embedding），给自动预检索用")
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("embed", help="给情节/观察补向量")
    p.add_argument("--limit", type=int, default=500)
    p.add_argument("--force", action="store_true", help="全部重算")
    p.add_argument("--stats", action="store_true", help="只看向量统计")
    p.add_argument("--with-cards", action="store_true", help="顺便给卡片算向量（事项聚类要用）")
    p.set_defaults(fn=cmd_embed)

    p = sub.add_parser("import", help="旧数据导入")
    p.add_argument(
        "action", choices=["scan", "stage", "commit"], help="scan=扫描；stage=转换；commit=入库"
    )
    p.add_argument("--source", default=None, help="旧宫殿根目录")
    p.add_argument("--limit", type=int, default=0, help="每个来源最多处理多少个文件（0=全部）")
    p.add_argument("--apply", action="store_true", help="commit 时真正写库")
    p.add_argument("--json", action="store_true", help="输出 JSON 而不是 Markdown")
    p.set_defaults(fn=cmd_import)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
