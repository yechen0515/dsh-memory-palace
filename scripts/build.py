#!/usr/bin/env python
"""一条命令出三件产物：wheel、sdist、npm tgz。

    python scripts/build.py            # 产物放 dist/
    python scripts/build.py --clean    # 先清 dist/

不装 npm 也能跑（只是不出 tgz）。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def run(cmd: list[str], *, cwd: Path = ROOT) -> int:
    print("$", " ".join(cmd))
    return subprocess.call(cmd, cwd=str(cwd))


def has(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def digest(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def clean_pycache() -> int:
    """删掉 __pycache__：.pyc 里嵌着打包机的源码绝对路径，不能进包。"""
    n = 0
    for p in ROOT.rglob("__pycache__"):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    return n


def main() -> int:
    if "--clean" in sys.argv and DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(exist_ok=True)

    removed = clean_pycache()
    if removed:
        print(f"清掉 {removed} 个 __pycache__")

    py = sys.executable
    rc = run([py, "-m", "pip", "wheel", "--no-deps", "-w", str(DIST), "."])
    if rc != 0:
        print("wheel 构建失败", file=sys.stderr)
        return rc

    rc = run([py, "-m", "build", "--sdist", "--outdir", str(DIST)])
    if rc != 0:
        print("sdist 构建失败（pip install build 装一下 build）", file=sys.stderr)
        return rc

    if has("npm"):
        # Windows 上 npm 是 npm.cmd，必须给完整路径，否则 CreateProcess 找不到
        npm = shutil.which("npm") or shutil.which("npm.cmd")
        rc = run([npm, "pack", "--pack-destination", str(DIST)])
        if rc != 0:
            print("npm pack 失败（不影响 wheel/sdist）", file=sys.stderr)
    else:
        print("跳过 npm tgz：没装 npm")

    # 整包：解压 → 双击 install.cmd
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        from make_bundle import build as build_bundle

        bundle = build_bundle()
        print(f"\n整包：{bundle.name}  {bundle.stat().st_size / 1024:.1f} KB")
    except Exception as e:  # noqa: BLE001
        print(f"整包生成失败（不影响三件产物）：{type(e).__name__}: {e}", file=sys.stderr)

    print("\n=== 产物 ===")
    for p in sorted(DIST.iterdir()):
        if p.is_file():
            print(f"  {p.name:52s} {p.stat().st_size / 1024:8.1f} KB  sha256:{digest(p)}")

    # 构建中间产物会带出旧的元数据（含作者名），随手清掉，免得被人连目录一起打包
    for junk in (ROOT / "build", ROOT / "palace_memory.egg-info"):
        if junk.exists():
            shutil.rmtree(junk, ignore_errors=True)
            print(f"  已清理 {junk.name}/")
    clean_pycache()

    print(f"\n目录：{DIST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
