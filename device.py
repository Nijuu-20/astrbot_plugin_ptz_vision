"""Single-device, local-only ONVIF transport and Windows pairing store."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import httpx
from defusedxml.ElementTree import fromstring

PLUGIN_ID = "astrbot_plugin_ptz_vision"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
PTZ = "http://www.onvif.org/ver20/ptz/wsdl"
WSS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
LAN = tuple(
    ipaddress.ip_network(s) for s in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")
)


class VisionError(Exception):
    """Only pass bounded, user-safe descriptions through the plugin boundary."""


class Rejected(VisionError):
    """Authentication was rejected. Do not automatically retry."""


class Unsupported(VisionError):
    """An optional operation or endpoint is unavailable."""


def write_atomic(path: Path, content: bytes) -> None:
    """Replace a single small file without exposing partially written state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with temp.open("xb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Device:
    host: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    port: int = 2020
    fingerprint: str = field(default="", repr=False)
    model: str = ""
    firmware: str = ""

    def __post_init__(self):
        try:
            addr = ipaddress.IPv4Address(self.host)
            if not any(addr in block for block in LAN) or self.port not in (80, 2020):
                raise ValueError
        except ValueError:
            raise VisionError(
                "仅支持局域网 IPv4 地址和 ONVIF 端口 2020、80。"
            ) from None
        if (
            not self.username
            or not self.password
            or len(self.username) > 64
            or len(self.password) > 256
        ):
            raise VisionError("请填写设备账号和设备管理密码。")

    def save(self, folder: Path) -> None:
        """Save only a verified pairing using the current Windows account."""
        import win32crypt

        if not self.fingerprint:
            raise VisionError("设备还未验证。")
        data = json.dumps(asdict(self), ensure_ascii=False).encode("utf8")
        blob = win32crypt.CryptProtectData(data, PLUGIN_ID, None, None, None, 1)
        write_atomic(folder / "camera.dpapi", blob)

    @classmethod
    def load(cls, folder: Path) -> Device:
        """Fail closed if the OS user changed or pairing is absent."""
        try:
            import win32crypt

            blob = (folder / "camera.dpapi").read_bytes()
            label, raw = win32crypt.CryptUnprotectData(blob, None, None, None, 1)
            device = cls(**json.loads(raw))
            if label != PLUGIN_ID or not device.fingerprint:
                raise ValueError
            return device
        except Exception:
            raise VisionError(
                "尚未配对或 Windows 用户已变更，请在本机重新配对。"
            ) from None


class Onvif:
    """Use only the selected LAN host, ignoring system proxies and redirects."""

    def __init__(self, device: Device):
        self.device = device
        self.offset = timedelta()
        self.base = f"http://{device.host}:{device.port}"
        self.client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=4,
            headers={"Connection": "close", "User-Agent": "TP-LINK_APP"},
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        await self.client.aclose()

    def _auth_header(self) -> str:
        nonce = secrets.token_bytes(16)
        created = (datetime.now(UTC) + self.offset).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = hashlib.sha1(
            nonce + created.encode() + self.device.password.encode("utf8")
        ).digest()
        return (
            "<wsse:Security><wsse:UsernameToken>"
            f"<wsse:Username>{escape(self.device.username)}</wsse:Username>"
            f'<wsse:Password Type="{WSS}username-token-profile-1.0#PasswordDigest">'
            f"{base64.b64encode(digest).decode()}</wsse:Password>"
            f'<wsse:Nonce EncodingType="{WSS}soap-message-security-1.0#Base64Binary">'
            f"{base64.b64encode(nonce).decode()}</wsse:Nonce>"
            f"<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>"
        )

    async def call(
        self,
        name: str,
        body: str = "",
        *,
        namespace: str = DEVICE,
        path: str = "/onvif/device_service",
        auth: bool = True,
    ) -> ET.Element:
        """Send one SOAP action. A timed-out move must never be replayed."""
        if not path.startswith("/onvif/") or any(ch in path for ch in "\\?#@:\r\n"):
            raise VisionError("设备返回了无效的 ONVIF 路径。")
        action = f'"{namespace}/{name}"'
        envelope = (
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            f'xmlns:t="{namespace}" xmlns:tt="http://www.onvif.org/ver10/schema" '
            f'xmlns:wsse="{WSS}wssecurity-secext-1.0.xsd" xmlns:wsu="{WSS}wssecurity-utility-1.0.xsd">'
            f"<s:Header>{self._auth_header() if auth else ''}</s:Header>"
            f"<s:Body><t:{name}>{body}</t:{name}></s:Body></s:Envelope>"
        )
        return await self._post(name, self.base + path, action, envelope)

    async def _post(
        self, name: str, url: str, action: str, envelope: str, *, timeout: float = 4
    ) -> ET.Element:
        """Send a SOAP envelope to an endpoint validated by the calling service."""
        headers = {
            "Content-Type": f"application/soap+xml; charset=utf-8; action={action}",
            "SOAPAction": action,
        }
        try:
            async with self.client.stream(
                "POST", url, headers=headers, content=envelope.encode(), timeout=timeout
            ) as res:
                if res.status_code in (401, 403):
                    raise Rejected("设备拒绝登录，请核对设备管理密码及摄像头时间。")
                if res.status_code in (404, 405, 501):
                    raise Unsupported(f"设备未提供 {name}。")
                data = bytearray()
                async for chunk in res.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 512 * 1024:
                        raise VisionError("摄像头返回的数据过大。")
        except httpx.HTTPError:
            raise VisionError(f"无法完成 {name}，请检查局域网和摄像头连接。") from None
        try:
            root = fromstring(bytes(data))
        except (ET.ParseError, ValueError):
            raise VisionError(f"{name} 返回的数据格式异常。") from None
        fault = root.find(".//{*}Fault")
        if fault is not None or res.status_code != 200:
            reason = " ".join(root.itertext()).casefold()
            if any(
                s in reason
                for s in ("authori", "authentic", "invalidsecurity", "failedcheck")
            ):
                raise Rejected("设备拒绝登录，请核对设备管理密码及摄像头时间。")
            raise Unsupported(f"摄像头未接受 {name}。")
        answer = root.find(".//{*}Body/{*}" + name + "Response")
        if answer is None:
            raise VisionError(f"{name} 未收到有效确认。")
        return answer

    async def identify(self) -> Device:
        """Check device identity before enabling video or movement."""
        try:
            clock = await self.call("GetSystemDateAndTime", auth=False)
            utc = clock.find(".//{*}UTCDateTime")
            if utc is not None:
                parts = [
                    int(utc.findtext(".//{*}" + k, ""))
                    for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")
                ]
                self.offset = datetime(*parts, tzinfo=UTC) - datetime.now(UTC)
        except (Unsupported, Rejected, ValueError, OverflowError):
            pass
        info = await self.call("GetDeviceInformation")
        model, firmware, serial, hardware = (
            info.findtext("{*}" + k, "").strip()
            for k in ("Model", "FirmwareVersion", "SerialNumber", "HardwareId")
        )
        if not serial or not model:
            raise VisionError("无法确认摄像头身份，暂不允许取景。")
        fingerprint = hashlib.sha256(
            f"{model}|{serial}|{hardware}".encode()
        ).hexdigest()
        if self.device.fingerprint and self.device.fingerprint != fingerprint:
            raise VisionError("设备身份与配对记录不一致，请检查地址并重新配对。")
        return Device(
            self.device.host,
            self.device.username,
            self.device.password,
            self.device.port,
            fingerprint,
            model[:80],
            firmware[:90],
        )
