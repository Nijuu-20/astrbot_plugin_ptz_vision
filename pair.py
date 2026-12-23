"""Desktop pairing. This window never opens the video stream or moves the lens."""

from __future__ import annotations

import asyncio
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import ttk

if __package__:
    from .device import PLUGIN_ID, Device, Onvif, VisionError
else:
    from device import PLUGIN_ID, Device, Onvif, VisionError


async def verify(device: Device, folder: Path) -> Device:
    async with Onvif(device) as camera:
        paired = await camera.identify()
    paired.save(folder)
    return paired


def run(folder: Path, host: str = ""):
    """Request the password directly from the user in a native desktop window."""
    try:
        current = Device.load(folder)
        host = current.host
        username = current.username
        port = str(current.port)
        del current
    except VisionError:
        username, port = "admin", "2020"
    root = tk.Tk()
    root.title("PTZ Vision · 配对摄像头")
    root.resizable(False, False)
    root.configure(bg="#f6f8fb")
    root.option_add("*Font", ("Microsoft YaHei UI", 10))
    panel = tk.Frame(root, bg="#f6f8fb", padx=28, pady=23)
    panel.grid(sticky="nsew")
    title = tk.Label(
        panel,
        text="连接本机摄像头",
        font=("Microsoft YaHei UI", 16, "bold"),
        fg="#13283e",
        bg="#f6f8fb",
    )
    title.grid(row=0, column=0, columnspan=2, sticky="w")
    tk.Label(
        panel,
        text="TP-LINK  ·  ONVIF    /    第一步只验证设备身份",
        fg="#4e6177",
        bg="#f6f8fb",
    ).grid(row=1, columnspan=2, sticky="w", pady=(4, 18))
    fields = []
    for row, (caption, value) in enumerate(
        [
            ("局域网地址", host),
            ("ONVIF 端口", port),
            ("设备账号", username),
            ("设备管理密码", ""),
        ],
        start=2,
    ):
        tk.Label(panel, text=caption, bg="#f6f8fb", fg="#22364d").grid(
            row=row, column=0, sticky="w", padx=(0, 16)
        )
        entry = ttk.Entry(panel, width=32, show="●" if row == 5 else "")
        entry.insert(0, value)
        entry.grid(row=row, column=1, sticky="ew", ipady=4, pady=5)
        fields.append(entry)
    tk.Label(
        panel,
        text="填写激活时设置的摄像头密码，勿填 TP-LINK 云账号密码。\n密码仅供此 Windows 用户加密保存，无需发到聊天中。",
        justify="left",
        bg="#f6f8fb",
        fg="#495d73",
    ).grid(row=6, columnspan=2, sticky="w", pady=(12, 0))
    status = tk.Label(
        panel, text="", justify="left", fg="#9e3625", bg="#f6f8fb", wraplength=405
    )
    status.grid(row=7, columnspan=2, sticky="w", pady=10)
    pool = ThreadPoolExecutor(max_workers=1)

    def submit(*_):
        if str(save["state"]) == "disabled":
            return
        try:
            device = Device(
                fields[0].get().strip(),
                fields[2].get().strip(),
                fields[3].get(),
                int(fields[1].get()),
            )
        except (VisionError, ValueError):
            status.config(text="请检查局域网地址、端口、账号和密码。")
            return
        fields[3].delete(0, tk.END)
        save.config(state="disabled")
        status.config(text="正在向摄像头验证身份…", fg="#395678")
        task = pool.submit(asyncio.run, verify(device, folder))

        def finish():
            if not task.done():
                root.after(100, finish)
                return
            try:
                result = task.result()
            except Exception as e:
                status.config(
                    text=str(e)
                    if isinstance(e, VisionError)
                    else "配对未完成，请检查本机环境及设备连接。",
                    fg="#a22c24",
                )
                save.config(state="normal")
                fields[3].focus_set()
                return
            status.config(
                text="配对成功  ·  "
                + result.model
                + "\n凭据已加密保存，可以关闭窗口。",
                fg="#12634e",
            )
            save.config(text="已配对")
            close.config(text="完成")

        root.after(100, finish)

    close = ttk.Button(panel, text="关闭", command=root.destroy)
    close.grid(row=8, column=0, sticky="w", ipady=4)
    save = ttk.Button(panel, text="验证并加密保存", command=submit)
    save.grid(row=8, column=1, sticky="e", ipady=4, ipadx=8)
    root.bind("<Return>", submit)
    root.update_idletasks()
    root.geometry(
        f"+{max(0, (root.winfo_screenwidth() - root.winfo_width()) // 2)}+{max(0, (root.winfo_screenheight() - root.winfo_height()) // 2)}"
    )
    root.lift()
    root.attributes("-topmost", True)
    root.after(450, lambda: root.attributes("-topmost", False))
    fields[3 if host else 0].focus_set()
    root.mainloop()
    pool.shutdown(wait=False)


if __name__ == "__main__":
    data = (
        Path(sys.argv[1]).resolve()
        if len(sys.argv) > 1
        else Path(__file__).resolve().parents[2] / "plugin_data" / PLUGIN_ID
    )
    run(data, sys.argv[2] if len(sys.argv) > 2 else "")
