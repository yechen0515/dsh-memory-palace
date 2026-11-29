"""安装向导（真正的窗口，不是终端）。

用 Python 自带的 tkinter，不需要额外装任何东西。
界面顺序跟终端向导一致：三样东西 + 一个“开始安装”按钮。
安装过程在后台线程里跑，窗口不卡，日志一行行往下滚。
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

from . import providers, quickstart

PAD = 12


class Wizard(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("记忆宫殿 · 安装向导")
        w, h = 780, 700
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.minsize(720, 620)
        try:
            ttk.Style(self).theme_use("vista")
        except tk.TclError:
            pass

        self._log_q: queue.Queue[str] = queue.Queue()
        self._busy = False

        self._build()
        self.after(120, self._drain_log)

    # ---------- 界面 ----------
    def _build(self) -> None:
        head = ttk.Frame(self, padding=(PAD, PAD, PAD, 4))
        head.pack(fill="x")
        ttk.Label(head, text="记忆宫殿 · 安装向导", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
        ttk.Label(
            head,
            text="给 AI 用的长期记忆。你只需要准备三样东西，剩下的我来配。",
            font=("Microsoft YaHei UI", 9),
            foreground="#555",
        ).pack(anchor="w", pady=(2, 0))

        body = ttk.Frame(self, padding=(PAD, 6, PAD, 6))
        body.pack(fill="both", expand=False)

        # 1) 模型
        f1 = ttk.LabelFrame(body, text=" 第 1 样：精炼用的 AI 模型（按用量收费，一天几分钱） ", padding=10)
        f1.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(f1)
        row.pack(fill="x")
        ttk.Label(row, text="厂家", width=6).pack(side="left")
        self.var_provider = tk.StringVar()
        self.cb_provider = ttk.Combobox(row, textvariable=self.var_provider, state="readonly", width=44)
        self.cb_provider["values"] = [v["label"] for _, v in providers.llm_choices()]
        self.cb_provider.current(0)
        self.cb_provider.pack(side="left", padx=(0, 8))
        self.cb_provider.bind("<<ComboboxSelected>>", lambda _e: self._sync_provider())
        self.lnk_key = ttk.Label(row, text="去哪拿 key", foreground="#0a66c2", cursor="hand2")
        self.lnk_key.pack(side="left")
        self.lnk_key.bind("<Button-1>", lambda _e: self._open_key_url())

        row2 = ttk.Frame(f1)
        row2.pack(fill="x", pady=(8, 0))
        ttk.Label(row2, text="API Key", width=6).pack(side="left")
        self.var_key = tk.StringVar()
        self.ent_key = ttk.Entry(row2, textvariable=self.var_key, show="●", width=56)
        self.ent_key.pack(side="left", padx=(0, 8))
        self.btn_test = ttk.Button(row2, text="测试连接", command=self._test_llm)
        self.btn_test.pack(side="left")
        self.lbl_llm_hint = ttk.Label(f1, text="", foreground="#666")
        self.lbl_llm_hint.pack(anchor="w", pady=(6, 0))
        self._sync_provider()

        # 2) 向量
        f2 = ttk.LabelFrame(body, text=" 第 2 样：向量（让 AI 能“按意思”找记忆） ", padding=10)
        f2.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(f2)
        row.pack(fill="x")
        ttk.Label(row, text="方式", width=6).pack(side="left")
        self.var_embed = tk.StringVar()
        self.cb_embed = ttk.Combobox(row, textvariable=self.var_embed, state="readonly", width=60)
        self.cb_embed["values"] = [v["label"] for _, v in providers.embed_choices()]
        self.cb_embed.current(0)
        self.cb_embed.pack(side="left")
        self.cb_embed.bind("<<ComboboxSelected>>", lambda _e: self._sync_embed())

        self.frm_embed_extra = ttk.Frame(f2)
        self.frm_embed_extra.pack(fill="x", pady=(8, 0))
        ttk.Label(self.frm_embed_extra, text="Key", width=6).pack(side="left")
        self.var_embed_key = tk.StringVar()
        self.ent_embed_key = ttk.Entry(self.frm_embed_extra, textvariable=self.var_embed_key, show="●", width=56)
        self.ent_embed_key.pack(side="left", padx=(0, 8))
        self.btn_test_embed = ttk.Button(self.frm_embed_extra, text="测试", command=self._test_embed)
        self.btn_test_embed.pack(side="left")
        self.lbl_embed_hint = ttk.Label(f2, text="", foreground="#666")
        self.lbl_embed_hint.pack(anchor="w", pady=(6, 0))
        self._sync_embed()

        # 3) 目录
        f3 = ttk.LabelFrame(body, text=" 第 3 样：记忆库放哪 ", padding=10)
        f3.pack(fill="x")
        row = ttk.Frame(f3)
        row.pack(fill="x")
        self.var_home = tk.StringVar(value=str(quickstart.DEFAULT_HOME))
        ttk.Entry(row, textvariable=self.var_home, width=64).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="浏览…", command=self._pick_home).pack(side="left")
        ttk.Label(
            f3,
            text="这个文件夹就是你的全部记忆本体：别删、要备份。不要选正在用的旧记忆库。",
            foreground="#a33",
        ).pack(anchor="w", pady=(6, 0))

        # 底部
        foot = ttk.Frame(self, padding=(PAD, 4, PAD, PAD))
        foot.pack(fill="both", expand=True)
        row = ttk.Frame(foot)
        row.pack(fill="x")
        self.btn_install = ttk.Button(row, text="开始安装", command=self._install)
        self.btn_install.pack(side="left")
        self.var_reg_schedule = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="注册每天 03:00 自动整理", variable=self.var_reg_schedule).pack(
            side="left", padx=(10, 0)
        )
        self.lbl_status = ttk.Label(row, text="", foreground="#0a6")
        self.lbl_status.pack(side="left", padx=(12, 0))
        self.pb = ttk.Progressbar(foot, mode="indeterminate")
        self.pb.pack(fill="x", pady=(8, 6))

        self.txt = tk.Text(foot, height=12, wrap="word", font=("Consolas", 9))
        self.txt.pack(fill="both", expand=True)
        self.txt.configure(state="disabled")

    # ---------- 联动 ----------
    def _provider_key(self) -> str:
        idx = self.cb_provider.current()
        return providers.llm_choices()[idx][0]

    def _embed_key(self) -> str:
        idx = self.cb_embed.current()
        return providers.embed_choices()[idx][0]

    def _sync_provider(self) -> None:
        p = providers.llm(self._provider_key())
        self.lbl_llm_hint.configure(
            text=f"地址：{p['base_url']}　模型：{p['model']}　（跑不通可改 data/settings.json）"
        )

    def _sync_embed(self) -> None:
        k = self._embed_key()
        p = providers.embed(k)
        if k == "skip":
            self.lbl_embed_hint.configure(text="跳过：记忆照样能用，只是只能按关键词搜。")
            self.frm_embed_extra.pack_forget()
            return
        if not p.get("needs_key"):
            self.lbl_embed_hint.configure(
                text="本地模型不用 key，但要先启动服务（例如 Ollama：ollama pull bge-m3）。"
            )
            self.frm_embed_extra.pack_forget()
            return
        self.frm_embed_extra.pack(fill="x", pady=(8, 0))
        self.lbl_embed_hint.configure(text=f"地址：{p['base_url']}　模型：{p['model']}")

    def _open_key_url(self) -> None:
        p = providers.llm(self._provider_key())
        if p.get("key_url"):
            webbrowser.open(p["key_url"])

    def _pick_home(self) -> None:
        d = filedialog.askdirectory(title="选一个文件夹放记忆库")
        if d:
            self.var_home.set(d)

    def _log(self, line: str) -> None:
        self._log_q.put(line)

    def _drain_log(self) -> None:
        try:
            while True:
                line = self._log_q.get_nowait()
                self.txt.configure(state="normal")
                self.txt.insert("end", line + "\n")
                self.txt.see("end")
                self.txt.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(120, self._drain_log)

    # ---------- 动作 ----------
    def _test_llm(self) -> None:
        p = providers.llm(self._provider_key())
        key = self.var_key.get().strip()
        if not key:
            messagebox.showinfo("还差一步", "先把 API Key 粘进来。")
            return
        self.lbl_llm_hint.configure(text="正在测试……", foreground="#666")

        def work():
            ok, why = quickstart.probe_llm(p["base_url"], p["model"], key)
            self.after(0, lambda: self.lbl_llm_hint.configure(
                text=("✅ " if ok else "⚠️ ") + why, foreground="#0a6" if ok else "#a33"))

        threading.Thread(target=work, daemon=True).start()

    def _test_embed(self) -> None:
        p = providers.embed(self._embed_key())
        key = self.var_embed_key.get().strip()
        self.lbl_embed_hint.configure(text="正在测试……", foreground="#666")

        def work():
            ok, why = quickstart.probe_embed(p["base_url"], p["model"], key)
            self.after(0, lambda: self.lbl_embed_hint.configure(
                text=("✅ " if ok else "⚠️ ") + why, foreground="#0a6" if ok else "#a33"))

        threading.Thread(target=work, daemon=True).start()

    def _install(self) -> None:
        if self._busy:
            return
        home = Path(self.var_home.get().strip() or str(quickstart.DEFAULT_HOME)).expanduser()
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("这个目录用不了", f"{home}\n\n{e}")
            return
        if (home / "data" / "default.db").exists() or any((home / "data").glob("*.db")):
            if not messagebox.askyesno(
                "这个目录已经有记忆库",
                f"{home}\n\n里面已经有库了。继续会在原库上补配置，不会删数据。要继续吗？",
            ):
                return

        self._busy = True
        self.btn_install.configure(state="disabled")
        self.pb.start(12)
        self.lbl_status.configure(text="正在安装……", foreground="#666")

        def work():
            try:
                quickstart.perform_install(
                    llm_provider=self._provider_key(),
                    llm_key=self.var_key.get().strip(),
                    embed_mode=self._embed_key(),
                    embed_key=self.var_embed_key.get().strip(),
                    embed_base=None,
                    embed_model=None,
                    home=str(home),
                    schedule=self.var_reg_schedule.get(),
                    log=self._log,
                )
                self.after(0, self._done, True)
            except Exception as e:  # noqa: BLE001
                self._log(f"出错了：{type(e).__name__}: {e}")
                self.after(0, self._done, False)

        threading.Thread(target=work, daemon=True).start()

    def _done(self, ok: bool) -> None:
        self._busy = False
        self.pb.stop()
        self.btn_install.configure(state="normal")
        if ok:
            self.lbl_status.configure(text="装好了 ✅ 重开一次 DSH 就能用", foreground="#0a6")
            messagebox.showinfo(
                "装好了",
                "记忆库已经建好。\n\n下一步：关掉 DSH 再打开，AI 就会多出三个记忆工具。",
            )
        else:
            self.lbl_status.configure(text="没装完，看上面的日志", foreground="#a33")


def _relaunch_detached() -> bool:
    """Windows：用 pythonw 无控制台重启自己。

    python.exe 是控制台程序，哪怕弹的是图形窗口，底层仍挂着一个控制台。
    从 cmd 里启动时它会继承那个控制台，用户一关cmd，Windows 会给所有挂着的进程
    发关闭事件 —— 图形窗口也一起没了。所以这里换成 pythonw + DETACHED_PROCESS：
    完全脱离控制台，关哪个黑窗口都不影响。
    """
    if os.name != "nt":
        return False
    exe = Path(sys.executable)
    if exe.name.lower() != "python.exe":
        return False  # 已经是 pythonw，或者别的解释器
    pyw = exe.with_name("pythonw.exe")
    if not pyw.exists():
        return False
    subprocess.Popen(
        [str(pyw), "-m", "palace.cli", "quickstart", "--gui"],
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )
    return True


def main() -> int:
    if _relaunch_detached():
        return 0  # 交给无控制台的那个进程，自己能退就退
    try:
        app = Wizard()
    except tk.TclError as e:
        print(f"打不开窗口（没有图形界面？）：{e}\n可以改用终端向导：palace quickstart")
        return 2
    app.mainloop()
    return 0
