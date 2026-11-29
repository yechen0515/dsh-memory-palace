"""去重验收：向量聚类合并近似观察/事实 + 否定词安全阀。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

np = pytest.importorskip("numpy", reason="向量聚类测试需要 numpy（可选依赖，没装就跳过）")

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import config, db, dedupe, embed  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        FAILED.append(name)


def _init(tmp: Path):
    config.MIGRATIONS = HERE / "palace" / "migrations"
    config.DATA = tmp
    config.RAW = tmp / "raw"
    config.DB = tmp / "palace.db"
    con = db.connect(config.DB)
    db.apply_migrations(con)
    con.close()


def _add_obs(obs_id: str, statement: str, vec, confidence=0.8, episodes=None, version=1):
    con = db.connect()
    now = int(time.time())
    con.execute(
        "INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at) "
        "VALUES (?,?,?,?,?,'current',?)",
        (obs_id, statement, json.dumps(episodes or [], ensure_ascii=False), confidence, version, now),
    )
    con.execute(
        "INSERT INTO embeddings(kind,id,model,dim,vec,updated_at) VALUES ('observation',?,?,?,?,?)",
        (obs_id, embed.MODEL, len(vec), embed.to_blob(list(vec)), now),
    )
    con.commit()
    con.close()


def _current(kind: str) -> int:
    con = db.connect(readonly=True)
    n = con.execute(f"SELECT COUNT(*) AS n FROM {kind} WHERE status='current'").fetchone()["n"]
    con.close()
    return n


def test_merge(tmp: Path):
    print("\n[1] 近似观察合并（来源求并集）")
    _init(tmp)
    _add_obs("o1", "主人喜欢猫", [1.0, 0.0, 0.0], 0.9, ["e1"])
    _add_obs("o2", "主人很喜欢猫", [0.99, 0.01, 0.0], 0.7, ["e2"])
    _add_obs("o3", "婚礼在下个月", [0.0, 1.0, 0.0], 0.8, ["e3"])

    r = dedupe.dedupe_observations(threshold=0.93, apply=True)
    check("合并 1 组", r["clusters"] == 1, str(r))

    con = db.connect(readonly=True)
    cur = con.execute(
        "SELECT statement, source_episodes, version FROM observations WHERE status='current' ORDER BY statement"
    ).fetchall()
    sup = con.execute("SELECT COUNT(*) AS n FROM observations WHERE status='superseded'").fetchone()["n"]
    con.close()

    check("当前剩 2 条（合并后 1 + 独立的 1）", len(cur) == 2, str(len(cur)))
    merged = [x for x in cur if "猫" in x["statement"]]
    check("合并结果保留代表句", len(merged) == 1)
    if merged:
        eps = json.loads(merged[0]["source_episodes"])
        check("来源情节并集 = 2 个", sorted(eps) == ["e1", "e2"], str(eps))
        check("版本号提升", merged[0]["version"] >= 2, str(merged[0]["version"]))
    check("被合并的旧观察标 superseded 未删", sup == 2, f"superseded={sup}")

    r2 = dedupe.dedupe_observations(threshold=0.93, apply=True)
    check("再次运行无新合并（幂等）", r2["clusters"] == 0, str(r2))


def test_negation(tmp: Path):
    print("\n[2] 否定词安全阀")
    _init(tmp)
    _add_obs("n1", "主人喜欢猫", [1.0, 0.0, 0.0], 0.9, ["e1"])
    _add_obs("n2", "主人不喜欢猫", [0.99, 0.01, 0.0], 0.9, ["e2"])
    r = dedupe.dedupe_observations(threshold=0.93, apply=True)
    check("否定不一致不合并", r["clusters"] == 0, str(r))
    check("两条都还在", _current("observations") == 2, str(_current("observations")))


def test_facts(tmp: Path):
    print("\n[3] 事实聚类重建")
    _init(tmp)
    _add_obs("f1", "项目甲采用三层架构", [1.0, 0.0, 0.0], 0.8, ["e1"])
    _add_obs("f2", "项目甲采用三层架构设计", [0.995, 0.01, 0.0], 0.9, ["e2"])
    _add_obs("f3", "婚礼定在明年一月", [0.0, 1.0, 0.0], 0.7, ["e3"])

    r = dedupe.build_facts_clustered(threshold=0.90, apply=True)
    check("聚出 1 条事实", r["facts"] == 1, str(r))
    con = db.connect(readonly=True)
    f = con.execute("SELECT statement, source_observations FROM facts WHERE status='current'").fetchone()
    con.close()
    check("事实语句非空", bool(f and f["statement"]))
    if f:
        srcs = json.loads(f["source_observations"])
        check("事实来源 = 2 条观察", len(srcs) == 2, str(srcs))

    r2 = dedupe.build_facts_clustered(threshold=0.90, apply=True)
    check("重建幂等（事实数不变）", r2["facts"] == 1 and _current("facts") == 1, f"{r2} / {_current('facts')}")


def main() -> int:
    print("== 去重验收 ==")
    for fn in (test_merge, test_negation, test_facts):
        with tempfile.TemporaryDirectory() as td:
            fn(Path(td))
    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项: {FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
