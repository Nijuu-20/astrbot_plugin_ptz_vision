"""Verify that the optional compatibility probe only performs paired, read-only queries."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest
from astrbot_plugin_ptz_vision import check_camera
from astrbot_plugin_ptz_vision.camera import Camera
from astrbot_plugin_ptz_vision.device import Device

pytestmark = pytest.mark.asyncio


def space(kind: str) -> str:
    return (
        f"<{kind}><URI>urn:fixture:GenericSpace</URI>"
        "<XRange><Min>-1</Min><Max>1</Max></XRange>"
        "<YRange><Min>-1</Min><Max>1</Max></YRange>"
        f"</{kind}>"
    )


@pytest.mark.parametrize(
    ("relative", "status", "expected"),
    [(True, "IDLE", 0), (False, "IDLE", 2), (True, "UNKNOWN", 1)],
)
async def test_diagnostic_only_uses_read_operations(
    tmp_path, monkeypatch, capsys, relative, status, expected
):
    from hashlib import sha256

    mark = sha256(b"Example|not-public|demo").hexdigest()
    device = Device("192.168.1.24", "fake-account", "fake-pass", fingerprint=mark)
    monkeypatch.setattr(Device, "load", lambda path: device)
    calls = []
    location = f"http://{device.host}:2020/onvif/service"
    replies = {
        "GetSystemDateAndTime": "",
        "GetDeviceInformation": "<Model>Example</Model><SerialNumber>not-public</SerialNumber><HardwareId>demo</HardwareId>",
        "GetCapabilities": f"<Media><XAddr>{location}</XAddr></Media><PTZ><XAddr>{location}</XAddr></PTZ>",
        "GetProfiles": '<Profiles token="profile"><PTZConfiguration token="ptz"/></Profiles>',
        "GetConfigurationOptions": space("AbsolutePanTiltPositionSpace")
        + (space("RelativePanTiltTranslationSpace") if relative else ""),
        "GetStatus": f'<Position><PanTilt x="0.15" y="-0.42"/></Position><MoveStatus><PanTilt>{status}</PanTilt></MoveStatus>',
    }

    async def fake_call(self, action, *args, **kwargs):
        calls.append(action)
        return ET.fromstring(f"<Reply>{replies[action]}</Reply>")

    monkeypatch.setattr(Camera, "call", fake_call)
    assert await check_camera.check(tmp_path) == expected
    output = capsys.readouterr().out
    assert calls == list(replies) + (["GetStatus"] if status == "IDLE" else [])
    assert all(
        value not in output
        for value in (
            device.host,
            device.username,
            device.password,
            mark,
            "not-public",
            "0.15",
            "-0.42",
        )
    )
    assert ("待适配" in output) == (expected == 2)


async def test_pause_prevents_even_read_operations(tmp_path, monkeypatch):
    (tmp_path / "paused").touch()

    def forbidden(*args):
        pytest.fail("Paused probe opened device credentials")

    monkeypatch.setattr(Device, "load", forbidden)
    assert await check_camera.check(tmp_path) == 1


async def test_foreign_exceptions_are_redacted(tmp_path, monkeypatch, capsys):
    def unavailable(path):
        raise RuntimeError("sensitive diagnostic detail")

    monkeypatch.setattr(Device, "load", unavailable)
    assert await check_camera.check(tmp_path) == 1
    assert "sensitive" not in capsys.readouterr().out
