"""打一个"整包"：解压后双击 install.cmd 就能装。

不是 exe 安装器（没有下一步/卸载），但把该给的东西全放一处：
插件包、pip 包、源码包、说明、校验和、一个双击脚本。
"""

from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"

INSTALL_CMD = r"""@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo  ============================================
echo   记忆宫殿 - 安装
echo  ============================================
echo.

rem 找 python（where 输出的是完整路径，可能带空格，所以一律加引号调用）
set "PY="
for /f "delims=" %%P in ('where python.exe 2^>nul') do (
  if not defined PY set "PY=%%P"
)
if not defined PY (
  for /f "delims=" %%P in ('where python3.exe 2^>nul') do (
    if not defined PY set "PY=%%P"
  )
)
if not defined PY (
  echo  [!] 没找到 Python。
  echo.
  echo      这个工具需要 Python 3.10 或更新版本才能跑。
  echo      安装时请勾选 "Add Python to PATH"。
  echo.
  if not defined MEMORY_PALACE_DRYRUN start "" "https://www.python.org/downloads/windows/"
  pause
  exit /b 1
)

set "VER="
"!PY!" -c "import sys;print(sys.version.split()[0])" > "%TEMP%\mp_ver.txt" 2>nul
if exist "%TEMP%\mp_ver.txt" set /p VER=<"%TEMP%\mp_ver.txt"
del "%TEMP%\mp_ver.txt" >nul 2>nul
echo  [1/3] Python: "!PY!"  版本 !VER!
rem 版本必须 >= 3.10，否则后面会报一堆看不懂的语法错误
for /f "tokens=1,2 delims=." %%A in ("!VER!") do (
  set "MAJ=%%A"
  set "MIN=%%B"
)
if !MAJ! LSS 3 goto oldpy
if !MAJ! EQU 3 if !MIN! LSS 10 goto oldpy

if defined MEMORY_PALACE_DRYRUN (
  echo  [dry-run] 跳过 pip 安装与向导
  echo  [dry-run] 将安装: wheel\palace_memory-*.whl
  echo  [dry-run] 将运行: palace quickstart --gui
  goto :done
)

echo  [2/3] 安装记忆宫殿...
set "WHL="
for %%F in ("wheel\palace_memory-*.whl") do (
  if not defined WHL set "WHL=%%~fF"
)
if not defined WHL (
  echo  [!] 压缩包里缺少 wheel\palace_memory-*.whl
  pause
  exit /b 1
)
"!PY!" -m pip install --quiet --disable-pip-version-check --upgrade "!WHL!"
if errorlevel 1 (
  echo.
  echo  [!] 安装失败。如果提示找不到 pip，先运行：
  echo      "!PY!" -m ensurepip --upgrade
  echo  然后把上面的报错截图发给作者。
  pause
  exit /b 1
)

echo  [2.5/3] 环境体检...
echo.
echo  接下来在弹出的窗口里填三样：模型 key、向量方式、存放目录。
echo.
"!PY!" -m palace.cli doctor
if errorlevel 1 (
  echo.
  echo  [!] 环境体检没通过，先处理上面标 X 的项。
  pause
  exit /b 1
)
echo  [3/3] 打开安装向导...
if errorlevel 1 (
  echo.
  echo  窗口没打开？试试命令行版：
  echo      "!PY!" -m palace.cli quickstart
)

:oldpy
echo.
echo  [!] Python 版本太低（!VER!），需要 3.10 或更新版本。
echo      去 https://www.python.org/downloads/windows/ 装最新版，
echo      安装第一屏记得勾选 "Add Python to PATH"。
start "" "https://www.python.org/downloads/windows/"
pause
exit /b 1

:done
echo.
pause
"""

README_TXT = """记忆宫殿 · 怎么装
====================

一、你需要先有 Python
   版本 3.10 或更新。没有的话去 https://www.python.org/downloads/windows/
   下载安装，安装第一屏记得勾选 “Add Python to PATH”。

二、然后双击 install.cmd
   它会自动装好并弹出安装向导窗口。窗口里只需要填三样：
     1) 精炼用的模型（按用量收费，一天几分钱）——选一家，粘 API key
     2) 向量（让 AI 能按意思找记忆）——云端要 key，本地模型不要 key，也可以先跳过
     3) 记忆库放哪——直接回车用默认目录

三、装完
   关掉 DSH 再打开，AI 就会多出三个记忆工具：
     memory_recall / memory_status / memory_person

四、数据在哪
   你第 3 步选的那个文件夹。里面 data/*.db 是库，data/raw/ 是原文。
   删掉 = 没了，记得备份。

五、卸载
   删掉那个文件夹，再 pip uninstall palace-memory 就行。

想用命令行装（不用这个脚本）：
   pip install wheel\\palace_memory-0.1.13-py3-none-any.whl
   python -m palace.cli quickstart --gui

插件方式（如果你用 DSH）：
   把 plugin\\dsh-memory-palace-*.tgz 装成插件，首次启动会自动弹向导。

校验：
   SHA256SUMS.txt 里是每个文件的哈希，可以用 certutil -hashfile 文件 SHA256 对照。
"""


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def version() -> str:
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def build() -> Path:
    ver = version()
    stage = DIST / f"memory-palace-{ver}"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "wheel").mkdir(parents=True)
    (stage / "plugin").mkdir()
    (stage / "sdist").mkdir()

    for src, dst in (
        (ROOT / "README.md", stage / "README.md"),
        (ROOT / "LICENSE", stage / "LICENSE"),
        (ROOT / f"RELEASE-NOTES-{ver}.md", stage / "RELEASE-NOTES.md"),
    ):
        if src.exists():
            shutil.copy2(src, dst)

    for pat, sub in (
        (f"palace_memory-{ver}-py3-none-any.whl", "wheel"),
        (f"dsh-memory-palace-{ver}.tgz", "plugin"),
        (f"palace_memory-{ver}.tar.gz", "sdist"),
    ):
        src = DIST / pat
        if src.exists():
            shutil.copy2(src, stage / sub / pat)

    whl = stage / "wheel" / f"palace_memory-{ver}-py3-none-any.whl"
    if not whl.exists():
        raise SystemExit("缺少 wheel，先跑一次 scripts/build.py")

    (stage / "README.txt").write_text(README_TXT, encoding="utf-8-sig")
    (stage / "install.cmd").write_bytes(INSTALL_CMD.replace("\n", "\r\n").encode("utf-8"))

    files = sorted(p for p in stage.rglob("*") if p.is_file())
    sums = [f"{sha256(p)}  {p.relative_to(stage).as_posix()}" for p in files]
    (stage / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")

    out = DIST / f"memory-palace-{ver}-bundle.zip"
    if out.exists():
        out.unlink()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(stage.rglob("*")):
            z.write(p, f"memory-palace-{ver}/{p.relative_to(stage).as_posix()}")
    shutil.rmtree(stage)
    return out


if __name__ == "__main__":
    p = build()
    print(f"整包：{p}  {p.stat().st_size / 1024:.1f} KB")
