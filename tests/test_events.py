"""ONVIF V5 notifications, device consent and local delivery counters."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from time import monotonic
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

import pytest
from astrbot_plugin_ptz_vision import activity as metrics
from astrbot_plugin_ptz_vision import companion as bridge
from astrbot_plugin_ptz_vision.camera import Position
from astrbot_plugin_ptz_vision.device import Rejected, VisionError
from astrbot_plugin_ptz_vision.people import (
    FILTER,
    EntryLatch,
    PeopleFeed,
    person_flags,
)
from astrbot_plugin_ptz_vision.presets import Presets, View
from test_vision import HOME, PAIRED, SIDE, VIEWS
from test_vision import rig as rig

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def notify(
    stamp=NOW.isoformat(),
    op="Changed",
    topic="CellMotionDetector/People",
    name="IsPeople",
    value="true",
):
    return f"""<NotificationMessage xmlns="urn:wsn"><Topic>tns1:RuleEngine/{topic}</Topic>
      <Message><Message xmlns="urn:tt" PropertyOperation="{op}" UtcTime="{stamp}">
        <Data><SimpleItem Name="{name}" Value="{value}"/></Data></Message></Message>
      </NotificationMessage>"""


async def test_explicit_person_changes_only():
    samples = [
        notify(),
        notify(op="Initialized"),
        notify(op="Deleted"),
        notify(stamp="not-a-date"),
        notify(stamp=(NOW - timedelta(seconds=45)).isoformat()),
        notify(stamp=(NOW + timedelta(seconds=50)).isoformat()),
        notify(topic="CellMotionDetector/Motion"),
        notify(name="IsMotion"),
        notify(value="yes"),
        notify(value="false"),
        notify(topic="PeopleDetector/People", value="1"),
        notify(stamp="2026-01-01T00:00:00"),
        notify(name="Other", value="true"),
        notify(value="0"),
    ]
    assert person_flags(
        ET.fromstring("<Reply>" + "".join(samples) + "</Reply>"), NOW
    ) == [True, False, True, False]
    assert "PeopleDetector/People" in FILTER


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.2:1024/event-1024_1024",
        "http://192.168.1.1:1024/event-1025_1025",
        "http://192.168.1.1:1024/event-1024_1024?target=other",
        "http://user@192.168.1.1:2020/onvif/event_service",
        "http://192.168.1.1:1034/event-1034_1034",
        "http://192.168.1.1:2020/onvif/../event_service",
        "http://192.168.1.1:abc/event-1024_1024",
        "http://192.168.1.1:80/not_onvif",
    ],
)
async def test_ignore_untrusted_service_url(url):
    async with PeopleFeed(PAIRED) as feed:
        with pytest.raises(VisionError):
            feed._endpoint(url, pull=True)
        valid = "http://192.168.1.1:1024/event-1024_1024"
        assert feed._endpoint(valid, pull=True) == valid
        with pytest.raises(VisionError):
            feed._endpoint(valid)


async def test_latch_silence_reconnect_gaps_and_explicit_leave():
    latch = EntryLatch()
    assert latch.silence(9999) == 0
    assert not latch.update([], 200, 60)
    assert latch.silence(207) == 7
    assert latch.update([True, True], 208, 60)
    assert not latch.update([True, True], 210, 60)
    assert not latch.update([False, True], 211, 60)
    assert not latch.update([False], 220, 60)
    assert latch.update([True], 221, 60)
    assert not latch.update([True], 265, 60)
    assert latch.update([True], 325, 60)
    assert not latch.update([True, False], 390, 60)
    assert latch.silence(400) == 10
    latch.offline()
    assert latch.silence(410) == 0
    latch.update([], 431, 60)
    assert latch.silence(5000) == 0
    latch.update([], 5001, 60)
    assert latch.silence(5005) == 4
    assert latch.update([True], 5005, 60) and latch.silence(5006) == 1


@pytest.mark.parametrize(
    "case",
    [
        "off",
        "paused",
        "disabled",
        "manual",
        "busy",
        "job",
        "turn",
        "recent",
        "no-provider",
    ],
)
async def test_person_rejected_before_access(rig, case):
    rig.ctrl.config["people_enabled"] = True
    if case == "off":
        rig.ctrl.config["people_enabled"] = False
    if case == "paused":
        rig.ctrl.pause(True)
    if case == "disabled":
        rig.ctrl.switch_idle(False)
    if case == "manual":
        rig.ctrl.config["idle_enabled"] = False
    if case == "busy":
        rig.ctrl.busy_kind = "chat"
    if case == "job":
        rig.link.job = NS(done=lambda: False)
    if case == "turn":
        rig.ctrl.ignore_entries_until = monotonic() + 10
    if case == "recent":
        rig.ctrl.last_private = monotonic()
    if case == "no-provider":
        rig.ctrl.config["provider_id"] = ""
    before = rig.link.job
    rig.link._on_flags([True], rig.host.rec, VIEWS)
    assert rig.link.job is before and not rig.host.choices and not rig.lens.events


@pytest.mark.parametrize(
    "case",
    [
        "unmarked",
        "chat-only",
        "changed-auth",
        "changed-location",
        "ambiguous",
        "expired",
        "quiet",
        "sleep",
    ],
)
async def test_no_event_capture_when_ineligible(rig, case):
    rig.ctrl.config["people_enabled"] = True
    rec = dict(rig.host.rec)
    presets = VIEWS
    if case == "unmarked":
        rig.lens.point = Position(0.21, 0)
    if case == "chat-only":
        rig.lens.point = Position(0.5, 0)
    if case == "changed-auth":
        rec["authorization_version"] = "unrelated"
    if case == "changed-location":
        VIEWS.replace("一号位", View("新的", HOME, True)).store(rig.folder)
    if case == "ambiguous":
        presets = Presets(VIEWS.fingerprint, (*VIEWS.views, View("重复", HOME, True)))
        presets.store(rig.folder)
    if case == "quiet":
        rig.host.state["quiet_hours_active"] = True
    if case == "sleep":
        rig.host.sleep = "sleeping"
    await rig.link._cycle(
        arrival=bridge.Arrival(
            rec, presets, monotonic() - (18 if case == "expired" else 0), 9000
        )
    )
    assert (
        not rig.host.choices and "frame" not in rig.lens.events and not rig.host.signals
    )


async def test_person_original_view_only_and_option_to_decline(rig):
    rig.ctrl.config["people_enabled"] = True
    rig.host.choice = "不看"
    rig.host.expected_names = ["一号位"]
    rig.link._on_flags([True, True], rig.host.rec, VIEWS)
    task = rig.link.job
    rig.link._on_flags([True], rig.host.rec, VIEWS)
    await task
    assert rig.link.job is task and rig.host.choices == [["一号位"]]
    assert (
        rig.link.activity.counts["entries"] == 1
        and rig.link.activity.counts["declined"] == 1
    )
    assert rig.lens.events == ["prepare"] and rig.link.next_check == 0


async def test_no_reaim_for_stale_person_signal(rig, monkeypatch):
    rig.ctrl.config["people_enabled"] = True

    async def choose(names, *, arrival):
        rig.lens.point = SIDE
        return names[0]

    monkeypatch.setattr(rig.link, "_choose", choose)
    rig.link._on_flags([True], rig.host.rec, VIEWS)
    await rig.link.job
    assert rig.lens.events == ["prepare", "prepare"] and rig.lens.point == SIDE
    assert not rig.host.signals


async def test_listener_detaches_on_pause_and_auth_failure(rig, monkeypatch):
    opened = asyncio.Event()
    closed = asyncio.Event()

    class Feed:
        expires = float("inf")
        fail = False

        def __init__(self, device):
            assert device is PAIRED

        async def __aenter__(self):
            return self

        async def subscribe(self):
            if self.fail:
                raise Rejected("denied")

        async def pull(self):
            opened.set()
            await asyncio.Event().wait()

        async def __aexit__(self, *args):
            closed.set()

    monkeypatch.setattr(bridge, "PeopleFeed", Feed)
    rig.ctrl.config["people_enabled"] = True
    rig.link.ensure_feed()
    job = rig.link.feed_job
    rig.link.ensure_feed()
    assert rig.link.feed_job is job
    await asyncio.wait_for(opened.wait(), 1)
    rig.ctrl.switch_idle(False)
    rig.link.forget()
    await asyncio.wait_for(closed.wait(), 1)
    await asyncio.gather(job, return_exceptions=True)
    assert job.cancelled() and not rig.link.recent and rig.link.feed_state == "未连接"
    assert rig.link.latch.online_since is None
    Feed.fail = True
    rig.ctrl.switch_idle(True)
    rig.link.ensure_feed()
    await asyncio.wait_for(rig.link.feed_job, 1)
    bad = rig.link.feed_job
    assert rig.link._auth_failed and "认证失败" in rig.link.feed_state
    rig.link.ensure_feed()
    assert rig.link.feed_job is bad and not rig.lens.events


@pytest.mark.parametrize(
    ("state", "outcome"),
    [
        ({"status": "delivered", "delivered": True}, "delivered"),
        ({"status": "delivered", "delivered": False}, None),
        ({"status": "skipped", "reason": "signal_expired"}, "expired"),
        ({"status": "skipped", "reason": "blocked"}, "skipped"),
        ({"status": "pending", "delivered": False}, None),
        ({"status": "delivered", "delivered": True, "contact_id": "wrong"}, None),
    ],
)
async def test_receipts_are_distinct_redacted_and_counted_once(rig, state, outcome):
    rig.host.answer = {"accepted": True, "contact_id": "fake-id"}
    await rig.link._cycle()
    a = rig.link.activity
    assert (
        a.counts["submitted"] == a.counts["accepted"] == 1
        and a.counts["delivered"] == 0
    )

    async def status(**args):
        assert args["contact_id"] == "fake-id" and args["authorization_version"] == "v1"
        return {"contact_id": "fake-id", **state}

    rig.host.get_proactive_contact_status = status
    await rig.link.refresh_delivery()
    await rig.link.refresh_delivery()
    assert sum(a.counts[k] for k in ("delivered", "expired", "skipped")) == int(
        outcome is not None
    )
    if outcome:
        assert a.counts[outcome] == 1 and not a.pending
    else:
        assert a.pending
    disk = json.loads(a.path.read_bytes())
    assert set(disk) == set(metrics.COUNTERS) | {"date"}
    assert all(type(disk[k]) is int for k in metrics.COUNTERS)
    assert metrics.Activity(rig.folder).counts == a.counts
    assert not metrics.Activity(rig.folder).pending


async def test_budget_rejection_revocation_and_date_rollover(rig, monkeypatch):
    rig.host.answer = {"accepted": False, "reason": "daily_budget_exhausted"}
    await rig.link._cycle()
    a = rig.link.activity
    assert a.counts["rejected"] == 1 and "额度已满" in a.material and not a.pending
    assert not rig.link._offers
    rig.host.answer = {"accepted": True, "contact_id": "fake-id"}
    await rig.link._cycle()
    assert a.pending
    rig.host.rec["authorization_version"] = "v2"
    await rig.link.refresh_delivery()
    assert not a.pending and a.counts["delivered"] == 0
    monkeypatch.setattr(metrics, "today", lambda: "2027-01-02")
    a.bump("entry_choices")
    assert sum(a.counts.values()) == 1 and a.date == "2027-01-02"
    a.result(None, "v2")
    assert a.counts["unknown"] == 1 and not a.pending
