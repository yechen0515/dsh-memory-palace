"""关系记忆验收：印象 → 结论 + 按人检索。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytest.importorskip("numpy", reason="关系聚类测试需要 numpy（可选依赖，没装就跳过）")

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from palace import people as _p


def _first_person() -> str:
    return (_p.person_names() or ["主人"])[0]


from palace import config, db, embed, recall, relations  # noqa: E402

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
    # 空库也要有人物名单，否则人物路不启用
    ppl = tmp / "people.json"
    ppl.parent.mkdir(parents=True, exist_ok=True)
    ppl.write_text(json.dumps({"people": {"主人": ["主人"]}, "ai_names": []}, ensure_ascii=False), encoding="utf-8")
    _p._CACHE = None
    con = db.connect(config.DB)
    db.apply_migrations(con)
    con.close()


def _add_obs(oid: str, statement: str, vec, episodes, confidence=0.8):
    con = db.connect()
    now = int(time.time())
    con.execute(
        "INSERT INTO observations(id,statement,source_episodes,confidence,version,status,created_at) "
        "VALUES (?,?,?,?,1,'current',?)",
        (oid, statement, json.dumps(episodes, ensure_ascii=False), confidence, now),
    )
    con.execute(
        "INSERT INTO embeddings(kind,id,model,dim,vec,updated_at) VALUES ('observation',?,?,?,?,?)",
        (oid, embed.MODEL, len(vec), embed.to_blob(list(vec)), now),
    )
    con.commit()
    con.close()


def test_build(tmp: Path):
    print("\n[1] 印象 → 结论")
    _init(tmp)
    # 三条相似观察，来自 3 个情节 → 结论
    _add_obs("a1", "主人喜欢猫", [1.0, 0.0, 0.0, 0.0], ["e1"], 0.8)
    _add_obs("a2", "主人特别喜欢猫", [0.99, 0.01, 0.0, 0.0], ["e2"], 0.75)
    _add_obs("a3", "主人喜欢猫这种动物", [0.985, 0.02, 0.0, 0.0], ["e3"], 0.7)
    # 两条相似，只有 2 个情节 → 印象
    _add_obs("b1", "主人爱喝咖啡", [0.0, 1.0, 0.0, 0.0], ["e4"], 0.7)
    _add_obs("b2", "主人喜欢喝咖啡", [0.0, 0.99, 0.01, 0.0], ["e5"], 0.7)
    # 与人无关 → 跳过
    _add_obs("c1", "婚礼定在下个月", [0.0, 0.0, 1.0, 0.0], ["e6"], 0.8)

    r = relations.build_relations(threshold=0.82, apply=True)
    check("只处理关于人的观察", r["observations"] == 5, str(r["observations"]))
    check("结论 1 条 / 印象 1 条", r["conclusions"] == 1 and r["impressions"] == 1, str(r))

    rows = relations.list_relations()
    conclusions = [x for x in rows if x["level"] == "conclusion"]
    impressions = [x for x in rows if x["level"] == "impression"]
    check("结论来自 3 个情节", len(json.loads(conclusions[0]["source_episodes"])) >= 3 if conclusions else False)
    check("结论置信度更高", bool(conclusions and impressions and conclusions[0]["confidence"] > impressions[0]["confidence"]),
          f"{conclusions[0]['confidence'] if conclusions else '?'} vs {impressions[0]['confidence'] if impressions else '?'}")

    r2 = relations.build_relations(threshold=0.82, apply=True)
    check("重建幂等", r2["relations"] == 2, str(r2["relations"]))


def test_recall_person(tmp: Path):
    print("\n[2] 按人检索")
    _init(tmp)
    _add_obs("p1", "主人喜欢猫", [1.0, 0.0, 0.0], ["e1"], 0.8)
    _add_obs("p2", "主人特别喜欢猫", [0.99, 0.01, 0.0], ["e2"], 0.75)
    _add_obs("p3", "主人喜欢猫，还养了一只", [0.985, 0.02, 0.0], ["e3"], 0.7)
    relations.build_relations(threshold=0.82, apply=True)

    r = recall.search("主人喜欢什么")
    check("人物路被启用", "person" in r["diag"]["routes_used"], str(r["diag"]["routes_used"]))
    check("人物路不再标降级", "person" not in r["diag"]["routes_degraded"], str(r["diag"]["routes_degraded"]))
    kinds = {h["kind"] for h in r["results"]}
    check("结果含关系记忆", "relation" in kinds, str(kinds))
    rel = [h for h in r["results"] if h["kind"] == "relation"]
    check("关系结果带人物与层级", bool(rel and rel[0]["trace"].get("person") == _first_person()), str(rel[0]["trace"] if rel else None))


def main() -> int:
    print("== 关系记忆验收 ==")
    for fn in (test_build, test_recall_person):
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
