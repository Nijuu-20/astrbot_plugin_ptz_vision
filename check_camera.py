"""Read-only compatibility check for one previously paired ONVIF camera.

Run from data/plugins with the same Python and Windows user as AstrBot:
    python -m astrbot_plugin_ptz_vision.check_camera
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

if __name__ == "__main__" and not __package__:
    raise SystemExit(
        "请在 data/plugins 目录运行 python -m astrbot_plugin_ptz_vision.check_camera"
    )

from .camera import Camera
from .controller import DIRECTIONS
from .device import PLUGIN_ID, Device, VisionError


async def check(folder: Path) -> int:
    """Inspect advertised motion spaces and the current status, without issuing PTZ moves."""
    if (folder / "paused").exists():
        print("镜头处于暂停状态，未连接设备。")
        return 1
    try:
        device = Device.load(folder)
        async with asyncio.timeout(30), Camera(device) as camera:
            await camera.prepare()
            print("通过  已核对配对设备、媒体配置与云台服务")
            position = await camera.settled()
            print("通过  连续两次确认坐标稳定，运动状态为 IDLE")
            absolute = camera.absolute is not None and camera.absolute.contains(
                position
            )
            relative = camera.relative is not None and all(
                camera.relative.contains(delta) for delta in DIRECTIONS.values()
            )
    except VisionError as exc:
        print(f"未通过  {exc}")
        return 1
    except TimeoutError:
        print("未通过  读取设备状态超时。")
        return 1
    except Exception:
        # Third-party exception text may contain device addresses or credentials.
        print("未通过  运行环境或设备响应异常。请检查依赖和配对状态。")
        return 1
    print(
        "通过  绝对坐标范围覆盖当前位置"
        if absolute
        else "待适配  缺少匹配的绝对坐标范围，预设位与复位须进一步核实"
    )
    print(
        "通过  相对移动范围覆盖四个微调步长"
        if relative
        else "待适配  缺少匹配的相对移动范围，部分或全部方向微调不可用"
    )
    print("仅核对设备声明与状态。RTSP 解码、移动方向、停止和复位仍需实机验证。")
    return 0 if absolute and relative else 2


def main() -> int:
    """Use the installed plugin's data directory unless a custom data root is supplied."""
    parser = argparse.ArgumentParser(
        description="只读检查已配对的摄像头。不扫描网络、不转动、不取景、不调用模型。"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "plugin_data" / PLUGIN_ID,
        help="包含 camera.dpapi 的本机插件数据目录",
    )
    return asyncio.run(check(parser.parse_args().data_dir))


if __name__ == "__main__":
    raise SystemExit(main())
