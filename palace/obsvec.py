"""观察向量缓存（从 graph_recall.py 抽出来的公共件）。

原来这个函数挂在 graph_recall 里，但那个模块整体是废弃的图检索实现；
MCP 的观察路只是需要「观察 id + 归一化向量矩阵」，不该跟着一个死模块一起活。
"""
from __future__ import annotations

import sqlite3

try:  # 可选依赖：没装 numpy 就别让 MCP 起不来
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

from . import config

_OBSVEC = {}


def _con():
    con = sqlite3.connect(f"file:{config.DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def obs_vectors():
    """返回 (ids, 归一化矩阵)；矩阵按 DB 里的向量条数做缓存。"""
    if np is None:
        return ([], None)
    try:
        con = _con()
        n = con.execute("select count(*) from embeddings where kind='observation'").fetchone()[0]
        key = (str(config.DB), n)
        if key in _OBSVEC:
            return _OBSVEC[key]
        from . import embed

        ids, rows = [], []
        for r in con.execute(
            "select id, vec from embeddings where kind='observation' and model=?", (embed.MODEL,)
        ):
            ids.append(r["id"])
            rows.append(np.frombuffer(r["vec"], dtype=np.float32))
        con.close()
        if not rows:
            return ([], None)
        mat = np.stack(rows)
        mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9
        _OBSVEC.clear()
        _OBSVEC[key] = (ids, mat)
        return _OBSVEC[key]
    except Exception:
        return ([], None)
