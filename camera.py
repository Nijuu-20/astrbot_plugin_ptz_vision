"""Bounded ONVIF motion with feedback for the TL-IPC48AW-PLUS."""

from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element
from xml.sax.saxutils import escape

from .device import MEDIA, PTZ, Onvif, Unsupported, VisionError


@dataclass(frozen=True)
class Position:
    x: float
    y: float

    def __post_init__(self):
        if any(
            type(v) not in (int, float) or not math.isfinite(v) or not -1 <= v <= 1
            for v in (self.x, self.y)
        ):
            raise VisionError("无效的云台坐标。")

    def near(self, other: Position) -> bool:
        # Allow for stepper quantization, not a different field of view.
        return abs(self.x - other.x) < 0.004 and abs(self.y - other.y) < 0.012


@dataclass(frozen=True)
class Limits:
    left: float
    right: float
    down: float
    up: float

    def __post_init__(self):
        if not (-1 <= self.left < self.right <= 1 and -1 <= self.down < self.up <= 1):
            raise VisionError("不支持此设备的云台坐标系。")

    def contains(self, point: Position) -> bool:
        return self.left <= point.x <= self.right and self.down <= point.y <= self.up

    @classmethod
    def read(cls, options: Element, tag: str) -> Limits | None:
        for node in options.findall(".//{*}" + tag):
            if "GenericSpace" not in node.findtext("{*}URI", ""):
                continue
            try:
                return cls(
                    *(
                        float(node.findtext("{*}" + axis + "Range/{*}" + bound, ""))
                        for axis in ("X", "Y")
                        for bound in ("Min", "Max")
                    )
                )
            except ValueError:
                raise VisionError("摄像头的云台范围不完整。") from None
        return None


class Camera(Onvif):
    """Resolve the actual media profile and PTZ service on every new session."""

    move_attempted = False

    async def prepare(self) -> None:
        await self.identify()
        caps = await self.call("GetCapabilities", "<t:Category>All</t:Category>")

        def service(kind: str) -> str:
            uri = urlsplit(caps.findtext(f".//{{*}}{kind}/{{*}}XAddr", ""))
            if (
                uri.scheme != "http"
                or uri.netloc != urlsplit(self.base).netloc
                or not re.fullmatch(r"/onvif/[A-Za-z0-9_/-]+", uri.path)
            ):
                raise VisionError("无法确认本机配对摄像头的服务地址。")
            return uri.path

        self.ptz_path = service("PTZ")
        profiles = await self.call(
            "GetProfiles", namespace=MEDIA, path=service("Media")
        )
        for profile in profiles.findall("{*}Profiles"):
            conf = profile.find("{*}PTZConfiguration")
            if conf is not None and conf.get("token") and profile.get("token"):
                self.token = escape(profile.attrib["token"])
                config_token = escape(conf.attrib["token"])
                break
        else:
            raise VisionError("该设备没有可控制的云台配置。")
        try:
            options = await self.call(
                "GetConfigurationOptions",
                f"<t:ConfigurationToken>{config_token}</t:ConfigurationToken>",
                namespace=PTZ,
                path=self.ptz_path,
            )
        except Unsupported:
            options = await self.call("GetNodes", namespace=PTZ, path=self.ptz_path)
        self.absolute = Limits.read(options, "AbsolutePanTiltPositionSpace")
        self.relative = Limits.read(options, "RelativePanTiltTranslationSpace")

    async def _ptz(self, name: str, contents: str = "") -> Element:
        return await self.call(
            name,
            f"<t:ProfileToken>{self.token}</t:ProfileToken>" + contents,
            namespace=PTZ,
            path=self.ptz_path,
        )

    async def status(self) -> tuple[Position, bool]:
        reply = await self._ptz("GetStatus")
        point = reply.find(".//{*}Position/{*}PanTilt")
        if point is None or reply.findtext(".//{*}Error", "") not in ("", "0"):
            raise VisionError("读取云台状态失败。")
        try:
            pos = Position(float(point.attrib["x"]), float(point.attrib["y"]))
        except (KeyError, ValueError):
            raise VisionError("摄像头未返回有效位置。") from None
        moving = reply.findtext(".//{*}MoveStatus/{*}PanTilt", "").strip().lower()
        if moving not in ("idle", "moving"):
            raise VisionError("无法确认云台是否已停稳。")
        return pos, moving == "idle"

    async def settled(
        self, target: Position | None = None, *, timeout: float = 9
    ) -> Position:
        """Require two idle readings. Never describe a stale or in-motion view."""
        until = monotonic() + timeout
        previous = None
        while monotonic() < until:
            point, idle = await self.status()
            if idle and (target is None or point.near(target)):
                if previous and point.near(previous):
                    return point
                previous = point
            else:
                previous = None
            await asyncio.sleep(0.18)
        raise VisionError("云台未在时限内到达目标位置，已放弃本次取景。")

    async def stop(self) -> None:
        await self._ptz("Stop", "<t:PanTilt>true</t:PanTilt><t:Zoom>false</t:Zoom>")

    async def goto(self, dest: Position) -> Position:
        if not self.absolute or not self.absolute.contains(dest):
            raise VisionError("目标超出可用的绝对移动范围。")
        return await self._move("AbsoluteMove", "Position", dest, dest)

    async def nudge(self, origin: Position, delta: Position) -> Position:
        if not self.relative or not self.relative.contains(delta) or not self.absolute:
            raise VisionError("摄像头不支持该方向的移动或复位。")
        if max(abs(delta.x), abs(delta.y)) > 0.2 or (delta.x == delta.y == 0):
            raise VisionError("单次转动幅度不合适。")
        dest = Position(origin.x + delta.x, origin.y + delta.y)
        if not self.absolute.contains(dest):
            raise VisionError("已经接近云台限位。")
        return await self._move("RelativeMove", "Translation", delta, dest)

    async def _move(
        self, action: str, tag: str, amount: Position, target: Position
    ) -> Position:
        vec = f'<tt:PanTilt x="{amount.x:.6f}" y="{amount.y:.6f}"/>'
        try:
            self.move_attempted = True
            await self._ptz(action, f"<t:{tag}>{vec}</t:{tag}>")
            await asyncio.sleep(0.32)
            return await self.settled(target)
        except (VisionError, asyncio.CancelledError):
            try:
                await self.stop()
            except VisionError:
                pass
            raise
