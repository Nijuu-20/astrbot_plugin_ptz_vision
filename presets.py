"""Device-bound camera positions. The model can only select existing names."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .camera import Position
from .device import Device, VisionError, write_atomic


@dataclass(frozen=True)
class View:
    name: str
    point: Position
    idle: bool = False
    city: str = ""

    def __post_init__(self):
        if not isinstance(self.city, str) or not re.fullmatch(
            r"[\u3400-\u9fffA-Za-z0-9_-]{0,24}", self.city
        ):
            raise VisionError(
                "城市标签可留空，最多填写 24 个汉字、字母、数字、短横线或下划线。"
            )
        if (
            not isinstance(self.name, str)
            or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9_-]{1,16}", self.name)
            or self.name in ("当前", "左", "右", "上", "下", "不看")
            or type(self.idle) is not bool
            or not isinstance(self.point, Position)
        ):
            raise VisionError(
                "预设名称应为 1～16 个汉字、字母、数字、短横线或下划线，且不能与方向同名。"
            )


@dataclass(frozen=True)
class Presets:
    fingerprint: str
    views: tuple[View, ...] = ()

    def __post_init__(self):
        names = {v.name for v in self.views}
        if not self.fingerprint or len(names) != len(self.views) or len(names) > 16:
            raise VisionError("预设名称不能重复，最多保存 16 个位置。")

    @classmethod
    def load(cls, folder: Path, device: Device) -> Presets:
        path = folder / "positions.json"
        try:
            raw = json.loads(path.read_bytes())
            if raw["version"] != 1 or raw["fingerprint"] != device.fingerprint:
                raise VisionError("预设位属于另一台摄像头，请在本机重新标定。")
            return cls(
                raw["fingerprint"],
                tuple(
                    View(
                        v["name"], Position(**v["point"]), v["idle"], v.get("city", "")
                    )
                    for v in raw["views"]
                ),
            )
        except FileNotFoundError:
            return cls(device.fingerprint)
        except (TypeError, KeyError, ValueError, OSError):
            raise VisionError("无法读取预设位，请检查本机配置。") from None

    def store(self, folder: Path):
        payload = {"version": 1, **asdict(self)}
        write_atomic(
            folder / "positions.json",
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf8"),
        )

    @property
    def revision(self) -> str:
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True).encode()
        ).hexdigest()[:20]

    def get(self, name: str, *, autonomous: bool = False) -> View:
        for view in self.views:
            if view.name == name and (not autonomous or view.idle):
                return view
        raise VisionError("此位置不存在或未获本次观察授权。")

    def route(self, first: str, *, same_city: bool) -> tuple[View, ...]:
        """Never infer a city from a display name, device address or model output."""
        start = self.get(first, autonomous=True)
        route = [start]
        if same_city and start.city:
            for view in self.views:
                if (
                    view.idle
                    and view.city == start.city
                    and not any(view.point.near(prev.point) for prev in route)
                ):
                    route.append(view)
        return tuple(route)

    def replace(self, old_name: str, new: View | None) -> Presets:
        if old_name:
            self.get(old_name)
            views = tuple(new if v.name == old_name else v for v in self.views)
        else:
            views = (*self.views, new)
        return Presets(self.fingerprint, tuple(v for v in views if v is not None))
