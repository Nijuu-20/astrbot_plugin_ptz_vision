"""TP-LINK V5 person notifications over a short-lived ONVIF PullPoint."""

from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element
from xml.sax.saxutils import escape

from .device import WSS, Onvif, Unsupported, VisionError

EVENTS = "http://www.onvif.org/ver10/events/wsdl"
WSA = "http://www.w3.org/2005/08/addressing"
WSN = "http://docs.oasis-open.org/wsn/b-2"
ACTIONS = {
    "CreatePullPointSubscription": EVENTS
    + "/EventPortType/CreatePullPointSubscriptionRequest",
    "PullMessages": EVENTS + "/PullPointSubscription/PullMessagesRequest",
    "Unsubscribe": "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/UnsubscribeRequest",
}
# The advertised topic and the actual V5 wire topic differ. Unfiltered pulls
# on this firmware can return no notifications even while a person is present.
TOPICS = ("RuleEngine/PeopleDetector/People", "RuleEngine/CellMotionDetector/People")
FILTER = (
    '<tev:Filter><wsnt:TopicExpression Dialect="http://www.onvif.org/ver10/tev/topicExpression/ConcreteSet">'
    f"tns1:{TOPICS[0]}</wsnt:TopicExpression></tev:Filter>"
    "<tev:InitialTerminationTime>PT180S</tev:InitialTerminationTime>"
)


def instant(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("Missing camera time zone")
    return result.astimezone(UTC)


def person_flags(body: Element, now: datetime) -> list[bool]:
    """Only accept fresh, explicit changes. Motion, initial state and text are not arrivals."""
    changes = []
    for notice in body.findall("{*}NotificationMessage"):
        topic = notice.findtext("{*}Topic", "").strip().split(":", 1)[-1]
        if topic not in TOPICS:
            continue
        message = notice.find("{*}Message/{*}Message")
        if message is None or message.get("PropertyOperation") != "Changed":
            continue
        stamp = message.get("UtcTime")
        if stamp:
            try:
                if not -10 <= (now - instant(stamp)).total_seconds() <= 30:
                    continue
            except (ValueError, OverflowError):
                continue
        items = [
            it.get("Value", "").lower()
            for it in message.findall("{*}Data/{*}SimpleItem")
            if it.get("Name") == "IsPeople"
        ]
        if len(items) == 1 and items[0] in ("true", "false", "1", "0"):
            changes.append(items[0] in ("true", "1"))
    return changes


class EntryLatch:
    """Collapse repeated positives, including repeats across lease renewals."""

    def __init__(self):
        self.last_positive = float("-inf")
        self.active = False
        self.offline()

    def offline(self):
        # A disconnected camera cannot establish how long a scene was quiet.
        self.online_since = None
        self.last_pull = None

    def silence(self, now: float) -> float:
        if (
            self.last_pull is None
            or self.online_since is None
            or now - self.last_pull > 25
        ):
            return 0.0
        return max(0.0, now - max(self.online_since, self.last_positive))

    def update(self, flags: list[bool], now: float, rearm: int) -> bool:
        if self.last_pull is None or now - self.last_pull > 25:
            self.online_since = now
        self.last_pull = now
        # A queued enter followed by a leave is no longer actionable.
        entered = False
        for present in flags:
            if not present:
                self.active = False
                entered = False
                continue
            gap = now - self.last_positive
            if gap >= rearm or (not self.active and gap >= 3):
                entered = True
            self.last_positive = now
            self.active = True
        return entered


class PeopleFeed(Onvif):
    """Select only paired-camera endpoints, with no callback listener or credentials on disk."""

    endpoint = ""
    expires = 0.0

    def _endpoint(self, value: str, *, pull=False) -> str:
        # This V5 allocates one of ten pull endpoints, with the port repeated in the path.
        if value.startswith("/onvif/"):
            value = self.base + value
        try:
            url = urlsplit(value)
            if (
                url.scheme == "http"
                and url.hostname == self.device.host
                and not (url.username or url.password or url.query or url.fragment)
            ):
                port = url.port or 80
                if (
                    port == self.device.port
                    and re.fullmatch(r"/onvif/[A-Za-z0-9_/-]+", url.path)
                ) or (
                    pull
                    and 1024 <= port <= 1033
                    and url.path == f"/event-{port}_{port}"
                ):
                    # Never pass the original endpoint through to the HTTP client.
                    return f"http://{self.device.host}:{port}{url.path}"
        except ValueError:
            pass
        raise VisionError("无法确认事件接口属于配对摄像头。")

    async def _event(
        self, url: str, op: str, content: str = "", timeout: float = 5
    ) -> Element:
        action = ACTIONS[op]
        tag = "wsnt" if op == "Unsubscribe" else "tev"
        envelope = (
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            f'xmlns:tev="{EVENTS}" xmlns:tt="http://www.onvif.org/ver10/schema" '
            f'xmlns:wsa="{WSA}" xmlns:wsnt="{WSN}" xmlns:tns1="http://www.onvif.org/ver10/topics" '
            f'xmlns:wsse="{WSS}wssecurity-secext-1.0.xsd" xmlns:wsu="{WSS}wssecurity-utility-1.0.xsd">'
            f'<s:Header><wsa:Action s:mustUnderstand="true">{action}</wsa:Action>'
            f"<wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>"
            f"<wsa:ReplyTo><wsa:Address>{WSA}/anonymous</wsa:Address></wsa:ReplyTo>"
            f'<wsa:To s:mustUnderstand="true">{escape(url)}</wsa:To>{self._auth_header()}</s:Header>'
            f"<s:Body><{tag}:{op}>{content}</{tag}:{op}></s:Body></s:Envelope>"
        )
        async with asyncio.timeout(timeout + 1):
            return await self._post(op, url, f'"{action}"', envelope, timeout=timeout)

    async def subscribe(self):
        await self.identify()
        caps = await self.call("GetCapabilities", "<t:Category>All</t:Category>")
        service = caps.find(".//{*}Events")
        if service is None or service.findtext("{*}WSPullPointSupport") not in (
            "true",
            "1",
        ):
            raise Unsupported("本机未声明 ONVIF 事件拉取能力。")
        url = self._endpoint(service.findtext("{*}XAddr", ""))
        result = await self._event(url, "CreatePullPointSubscription", FILTER)
        address = result.findtext("{*}SubscriptionReference/{*}Address", "")
        self.endpoint = self._endpoint(address, pull=True)
        self._lease(result)
        if self.expires <= monotonic():
            raise Unsupported("摄像头提供的事件订阅时间过短。")

    def _lease(self, result: Element):
        try:
            seconds = (
                instant(result.findtext("{*}TerminationTime", ""))
                - instant(result.findtext("{*}CurrentTime", ""))
            ).total_seconds()
        except (ValueError, OverflowError):
            seconds = 180
        # Account for a pull response reporting the start of its long poll.
        self.expires = monotonic() + min(180, seconds) - 20

    async def pull(self) -> list[bool]:
        if not self.endpoint:
            raise VisionError("人形订阅尚未就绪。")
        result = await self._event(
            self.endpoint,
            "PullMessages",
            "<tev:Timeout>PT7S</tev:Timeout><tev:MessageLimit>15</tev:MessageLimit>",
            timeout=12,
        )
        self._lease(result)
        return person_flags(result, datetime.now(UTC) + self.offset)

    async def __aexit__(self, *args):
        try:
            if self.endpoint:
                with suppress(VisionError, TimeoutError):
                    await self._event(self.endpoint, "Unsubscribe", timeout=3)
                self.endpoint = ""
        finally:
            await super().__aexit__(*args)
