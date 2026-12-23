"""Test authority boundaries, motion rollback and image delivery using no actual devices."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

import httpx
import pytest
from astrbot_plugin_ptz_vision import companion as companion_module
from astrbot_plugin_ptz_vision import controller as mod
from astrbot_plugin_ptz_vision.camera import Camera, Limits, Position
from astrbot_plugin_ptz_vision.companion import HOST, READ, SIGNAL, Companion
from astrbot_plugin_ptz_vision.controller import Controller
from astrbot_plugin_ptz_vision.device import Device, Rejected, VisionError
from astrbot_plugin_ptz_vision.presets import Presets, View
from astrbot_plugin_ptz_vision.vision import describe, unpack

pytestmark = pytest.mark.asyncio
HOME = Position(0, 0)
SIDE = Position(-0.5, 0)
PAIRED = Device("192.168.1.1", "u", "placeholder", fingerprint="simulated")
VIEWS = Presets(
    "simulated",
    (
        View("一号位", HOME, True),
        View("二号位", SIDE, True),
        View("私聊位", Position(0.5, 0), False),
    ),
)


async def allowed():
    return True


class Lens:
    """Report actual, failed and externally moved positions."""

    move_attempted = False
    fail_return = False

    def __init__(self):
        self.point = HOME
        self.events = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def prepare(self):
        self.events.append("prepare")

    async def settled(self):
        return self.point

    async def status(self):
        return self.point, True

    async def goto(self, point):
        self.move_attempted = True
        self.events.append(point)
        if self.fail_return and point == HOME:
            raise VisionError("return failed")
        self.point = point
        return self.point

    async def capture(self, device, quality):
        self.events.append("frame")
        return (b"frame",) * (3 if quality == "motion" else 1)


class Host:
    def __init__(self, lens):
        self.lens = lens
        self.choices = []
        self.expected_names = ["一号位", "二号位"]
        self.frames = []
        self.answer = {"accepted": True}
        self.choice = "二号位"
        self.observation = "【值得分享】窗外出现彩虹。"
        self.signals = []
        self.state = dict(
            foreground_busy=False,
            quiet_hours_active=False,
            proactive_denied=False,
            minutes_since_last_user_msg=70,
            daily_limit=2,
            daily_used=2,
            share_channel_available=False,
        )
        self.sleep = "awake"
        self.rec = dict(
            ok=True,
            account_id="222",
            user_id="111",
            platform="unit-onebot",
            session_id="unit-onebot:FriendMessage:111",
            persona_id="test-persona",
            role_id="r1",
            window_id="w1",
            authorization_version="v1",
            capabilities=[READ, SIGNAL],
        )

    def get_registered_star(self, name):
        assert name == HOST
        return NS(name=HOST, activated=True, star_cls=NS(extension_api=self))

    def get_provider_by_id(self, key):
        return key == "vision"

    def get_extension_target(self, **kwargs):
        return dict(self.rec)

    async def get_role_context_snapshot(self, **kwargs):
        assert kwargs["window_id"] == "w1"
        assert kwargs["authorization_version"] == self.rec["authorization_version"]
        return {
            "schema": "companion.role-context-snapshot.v1",
            "proactive_status": self.state,
            "sleep_execution": {"state": self.sleep},
        }

    async def submit_proactive_signal(self, id, **kwargs):
        self.signals.append(kwargs)
        return self.answer

    async def llm_generate(self, **kwargs):
        assert kwargs["tools"] is None and kwargs["contexts"] == []
        assert kwargs["chat_provider_id"] == "vision"
        if "image_urls" not in kwargs:
            names = json.loads(kwargs["prompt"])["可选位置"]
            self.choices.append(names)
            assert names == self.expected_names
            return NS(completion_text=self.choice)
        self.lens.events.append(("describe", len(kwargs["image_urls"])))
        self.vision_prompt = kwargs["prompt"]
        self.vision_system = kwargs["system_prompt"]
        assert all(
            s.startswith("data:image/jpeg;base64,") for s in kwargs["image_urls"]
        )
        return NS(
            completion_text=self.frames.pop(0) if self.frames else self.observation
        )


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    lens = Lens()
    host = Host(lens)
    cfg = dict(
        platform_id="unit-onebot",
        bot_id="222",
        owner_id="111",
        persona_id="test-persona",
        enabled=True,
        provider_id="vision",
        idle_enabled=True,
        share_interesting=True,
    )
    (tmp_path / "camera.dpapi").touch()
    VIEWS.store(tmp_path)
    monkeypatch.setattr(Device, "load", lambda folder: PAIRED)
    monkeypatch.setattr(mod, "Camera", lambda device: lens)
    monkeypatch.setattr(mod, "capture", lens.capture)
    ctrl = Controller(tmp_path, cfg, host)
    ctrl.last_private = monotonic() - 3600
    link = Companion(None, ctrl)
    link.api = host
    link.token = "demo"
    link.next_check = 0
    return NS(lens=lens, host=host, ctrl=ctrl, link=link, folder=tmp_path)


async def test_motion_returns_before_model_and_leaves_no_artifacts(rig):
    obs = await rig.ctrl.observe("二号位", "手在做什么？", "motion", gate=allowed)
    assert obs.sequence and "三帧" in obs.material()
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME, ("describe", 3)]
    assert {x.name for x in rig.folder.iterdir()} == {"positions.json", "camera.dpapi"}
    assert not rig.ctrl.busy_kind and rig.ctrl.active is None


@pytest.mark.parametrize(
    ("target", "quality"),
    [
        ("当前", "standard"),
        ("私聊位", "standard"),
        ("左", "standard"),
        ("不存在", "standard"),
        ("一号位", "motion"),
    ],
)
async def test_idle_never_takes_free_angles_or_motion_frames(rig, target, quality):
    with pytest.raises(VisionError):
        await rig.ctrl.observe(target, "", "" + quality, gate=allowed, autonomous=True)
    assert not rig.lens.events


async def test_revoked_during_capture_restores_without_upload(rig, monkeypatch):
    granted = True

    async def gate():
        return granted

    async def revoke(device, quality):
        nonlocal granted
        granted = False
        return await rig.lens.capture(device, quality)

    monkeypatch.setattr(mod, "capture", revoke)
    with pytest.raises(VisionError, match="授权"):
        await rig.ctrl.observe("二号位", "", "standard", autonomous=True, gate=gate)
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME]


async def test_external_ptz_takes_priority_and_drops_stale_frame(rig, monkeypatch):
    async def interfere(device, quality):
        rig.lens.point = Position(0.8, 0.1)
        return await rig.lens.capture(device, quality)

    monkeypatch.setattr(mod, "capture", interfere)
    with pytest.raises(VisionError, match="角度改变"):
        await rig.ctrl.observe("二号位", "", "standard", gate=allowed)
    assert rig.lens.events == ["prepare", SIDE, "frame"]


async def test_failed_return_stops_all_future_reads(rig):
    rig.lens.fail_return = True
    with pytest.raises(VisionError, match="未确认云台复位"):
        await rig.ctrl.observe("二号位", "", "standard", gate=allowed)
    assert not rig.ctrl.available and (rig.folder / "paused").exists()
    with pytest.raises(VisionError):
        await rig.ctrl.manage("move", "一号位")
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME]


@pytest.mark.parametrize("stop_all", [False, True])
async def test_control_during_capture_never_cancels_parent_or_queues_motion(
    rig, monkeypatch, stop_all
):
    started = asyncio.Event()

    async def block(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(mod, "capture", block)

    async def chat():
        with pytest.raises(VisionError, match="取消"):
            await rig.ctrl.observe(
                "二号位", "", "standard", gate=allowed, autonomous=True
            )
        return "alive"

    chat_task = asyncio.create_task(chat())
    await asyncio.wait_for(started.wait(), 2)
    with pytest.raises(VisionError, match="正在使用"):
        await rig.ctrl.manage("move", "一号位")
    if stop_all:
        rig.ctrl.pause(True)
    else:
        rig.ctrl.switch_idle(False)
    assert await asyncio.wait_for(chat_task, 2) == "alive"
    assert rig.lens.point == (SIDE if stop_all else HOME)
    assert rig.ctrl.active is None and not rig.ctrl.busy_kind
    assert not rig.ctrl.idle_allowed
    assert rig.ctrl.available is not stop_all


async def test_idle_callback_and_private_digest_expiry_and_grant_change(rig):
    link, host = rig.link, rig.host
    req = dict(context=NS(key="w1"), role_id="r1", scope="private", user_id="111")
    await link.poll(req, scope="group")
    assert not link.job
    await link.poll(req, scope="private")
    assert link.job
    await link.job
    assert link.next_check > monotonic() + 1190
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME, ("describe", 1)]
    assert len(host.signals) == 1
    payload = host.signals[0]
    assert payload["urgency"] == "ambient" and payload["ttl_seconds"] == 600
    assert "media_ref" not in payload and "user_explicit" not in payload
    assert "彩虹" in payload["summary"] and "值得分享" not in payload["summary"]
    assert "彩虹" in await link.get_context(req, scope="private")
    assert not await link.get_context(req, scope="group")
    for changed in (
        dict(context=NS(key="w2")),
        dict(role_id="r2"),
        dict(user_id="777"),
    ):
        assert not await link.get_context({**req, **changed}, scope="private")
    host.rec["authorization_version"] = "v2"
    assert not await link.get_context(req, scope="private")
    host.rec["authorization_version"] = "v1"
    obs, ver = link.recent
    await link._offer(host.rec, obs, companion_module.SCENERY)
    assert len(host.signals) == 1
    link.recent = (replace(obs, noted=monotonic() - 901), ver)
    assert not await link.get_context(req, scope="private")
    assert not link.recent


@pytest.mark.parametrize(
    ("activity", "terms"),
    [
        ("【电脑前】有个人坐在电脑前，屏幕字看不清。", ("游戏", "忙")),
        ("【手柄】有人手持游戏手柄。", ("游戏",)),
        ("【卧床】有个人睁着眼躺在床上。", ("盹", "手机")),
        ("【卧床看手机】一个人躺在床上看手机。", ("刷",)),
        ("【看书】一个人正在看书。", ("书",)),
        ("【用餐】一个人正在吃饭。", ("吃",)),
    ],
)
async def test_idle_question_only_and_plain_private_digest(rig, activity, terms):
    rig.host.observation = activity
    await rig.link._cycle()
    # The vision provider caps the observation question at 160 characters.
    assert rig.host.vision_prompt.endswith(companion_module.IDLE_QUESTION)
    assert rig.lens.events.count("frame") == 1
    (signal,) = rig.host.signals
    assert signal["urgency"] == "ambient" and signal["purpose"] == "chat"
    assert signal["ttl_seconds"] == 600 and "user_explicit" not in signal
    summary = signal["summary"]
    assert all(word in summary for word in terms)
    assert summary.count("？") == 1
    fact = activity.split("】", 1)[1]
    assert all(
        word not in summary for word in (fact, "我看到", "二号位", "北京时间", "【")
    )
    req = dict(context=NS(key="w1"), role_id="r1", scope="private", user_id="111")
    digest = await rig.link.get_context(req, scope="private")
    assert fact in digest and "【" not in digest and "？" not in digest


@pytest.mark.parametrize(
    "activity",
    [
        "床上放着手机，椅子是空的。",
        "电脑前有一人，屏幕上写着【电脑前】。",
        "【电脑前】",
        "【电脑前】电脑前没有人。",
        "【卧床】一个人闭着眼，可能睡着了。",
        "【卧床】两个人在床边。",
        "【卧床】涉及隐私，不描述。",
        "【电脑前】【用餐】一个人坐着。",
        "【未知】有人玩手机。",
    ],
)
async def test_uncertain_or_contradictory_activity_cannot_offer(rig, activity):
    rig.host.observation = activity
    await rig.link._cycle()
    assert not rig.host.signals


@pytest.mark.parametrize("case", ["opt-out", "no-grant"])
async def test_activity_requires_both_opt_in_and_grant(rig, case):
    rig.host.observation = "【电脑前】一个人面向电脑。"
    if case == "opt-out":
        rig.ctrl.config["share_interesting"] = False
    else:
        rig.host.rec["capabilities"] = [READ]
    await rig.link._cycle()
    assert rig.link.recent and not rig.host.signals


async def test_activity_cooldown_survives_view_wording_and_topic_changes(
    rig, monkeypatch
):
    rig.host.observation = "【电脑前】一人坐在显示器前。"
    await rig.link._cycle()
    rig.host.observation = "【卧床】一个人睁着眼躺在床上。"
    await rig.link._cycle()
    rig.host.choice = "一号位"
    rig.host.observation = "【手柄】有人在电脑前握着游戏手柄。"
    await rig.link._cycle()
    assert len(rig.host.signals) == 2
    assert rig.lens.events.count("frame") == 3
    rig.host.observation = "【电脑前】一个人面向显示器。"
    monkeypatch.setattr(companion_module, "monotonic", lambda: monotonic() + 3601)
    await rig.link._cycle()
    assert len(rig.host.signals) == 3
    assert rig.host.signals[0]["summary"] != rig.host.signals[-1]["summary"]


@pytest.mark.parametrize(
    "case",
    [
        "no-grant",
        "wrong-user",
        "sleep",
        "quiet",
        "busy",
        "just-chatted",
        "denied",
        "unlisted",
        "skip",
    ],
)
async def test_idle_rejects_ineligible_or_declined_cycles(rig, case):
    host = rig.host
    if case == "no-grant":
        host.rec["capabilities"] = [SIGNAL]
    elif case == "wrong-user":
        host.rec["user_id"] = "333"
    elif case == "sleep":
        host.sleep = "sleeping"
    elif case == "quiet":
        host.state["quiet_hours_active"] = True
    elif case == "busy":
        host.state["foreground_busy"] = True
    elif case == "just-chatted":
        host.state["minutes_since_last_user_msg"] = 1
    elif case == "denied":
        host.state["proactive_denied"] = True
    elif case == "unlisted":
        host.choice = "向右看"
    else:
        host.choice = "不看"
    await rig.link._cycle()
    assert not rig.lens.events and not host.signals and not rig.link.recent


@pytest.mark.parametrize("case", ["ordinary", "no-signal"])
async def test_normal_room_or_missing_signal_grant_never_contacts(rig, case):
    if case == "ordinary":
        rig.host.observation = "桌上有一把椅子。"
    else:
        rig.host.rec["capabilities"] = [READ]
    await rig.link._cycle()
    assert rig.link.recent and not rig.host.signals


async def test_broken_capture_and_no_image_never_become_observations(rig):
    frame = b"\xff\xd8demo\xff\xd9"
    blob = len(frame).to_bytes(4, "big") + frame
    assert unpack(blob * 3, 3) == (frame,) * 3
    for bad in (b"", blob + blob, blob[:-1], blob[4:], blob + b"excess"):
        with pytest.raises(VisionError):
            unpack(bad, 1)
    rig.host.observation = "NO_IMAGE"
    with pytest.raises(VisionError):
        await describe(rig.host, "vision", (frame,), "")
    with pytest.raises(VisionError):
        await describe(rig.host, "vision", (), "")


async def test_expiration_runs_even_when_there_is_no_future_conversation(
    rig, monkeypatch
):
    expired = asyncio.Event()
    monkeypatch.setattr(companion_module, "MAX_AGE", 0.06)
    real_clear = rig.link._clear_digest

    def clear():
        if rig.link.recent:
            expired.set()
        real_clear()

    monkeypatch.setattr(rig.link, "_clear_digest", clear)
    rig.link._remember(mod.Observation("一号位", "12:00", "test", monotonic()), "v1")
    assert rig.link.recent
    await asyncio.wait_for(expired.wait(), 2)
    assert rig.link.recent is None and rig.link._expiry is None


async def test_disabling_idle_leaves_requested_private_observation_intact(
    rig, monkeypatch
):
    async def toggle(device, quality):
        rig.ctrl.switch_idle(False)
        return await rig.lens.capture(device, quality)

    monkeypatch.setattr(mod, "capture", toggle)
    obs = await rig.ctrl.observe("二号位", "", "motion", gate=allowed)
    assert obs.sequence and rig.ctrl.available and not rig.ctrl.idle_allowed
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME, ("describe", 3)]


async def test_expired_panel_never_moves_to_redefined_position(rig):
    before = VIEWS.revision
    await rig.ctrl.manage("edit", "二号位", revision=before, name="侧面", idle=False)
    with pytest.raises(VisionError, match="刷新"):
        await rig.ctrl.manage("move", "一号位", revision=before)
    assert not rig.lens.events
    assert [v.name for v in rig.ctrl.setup()[1].views if v.idle] == ["一号位"]


async def test_revocation_before_private_response_discards_result(rig):
    async def pause_while_inferring(**kwargs):
        rig.ctrl.pause(True)
        return NS(completion_text="should never reach the user")

    rig.host.llm_generate = pause_while_inferring
    with pytest.raises(VisionError):
        await rig.ctrl.observe("一号位", "", "standard", gate=allowed)
    assert not rig.ctrl.last and not rig.ctrl.available


async def test_pairing_must_match_presets_and_cannot_rebind_by_address(rig):
    changed = replace(PAIRED, fingerprint="different")
    with pytest.raises(VisionError, match="另一台"):
        Presets.load(rig.folder, changed)
    for address in (
        "127.0.0.1",
        "8.8.8.8",
        "example.org",
        "192.168.2.1@evil.example",
        "169.254.1.1",
    ):
        with pytest.raises(VisionError):
            replace(PAIRED, host=address)
    with pytest.raises(VisionError):
        View("当前", HOME, True)
    with pytest.raises(VisionError):
        VIEWS.replace("", View("一号位", SIDE))
    with pytest.raises(VisionError):
        Position(float("nan"), 0)
    assert not rig.lens.events


async def test_foreign_service_host_rejected_before_profile_or_movement():
    calls = []

    async def respond(req):
        calls.append(req.url.host)
        return httpx.Response(
            200,
            content=b"<Envelope><Body><GetCapabilitiesResponse><PTZ><XAddr>http://192.168.1.56:2020/onvif/service</XAddr></PTZ></GetCapabilitiesResponse></Body></Envelope>",
        )

    async with Camera(PAIRED) as cam:

        async def identify():
            return PAIRED

        cam.identify = identify
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            original = cam.client
            cam.client = client
            try:
                with pytest.raises(VisionError, match="服务地址"):
                    await cam.prepare()
            finally:
                cam.client = original
    assert calls == [PAIRED.host]


async def test_failed_login_never_replays_or_exposes_credentials():
    requests = []

    async def respond(req):
        requests.append(req)
        return httpx.Response(401, content=b"private response bytes")

    async with Camera(PAIRED) as cam:
        await cam.client.aclose()
        cam.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with pytest.raises(Rejected) as err:
            await cam.call("GetDeviceInformation")
        assert len(requests) == 1
        assert "private response" not in str(err.value)
        assert PAIRED.password not in repr(PAIRED)
        assert PAIRED.password.encode() not in requests[0].content
        assert b"PasswordDigest" in requests[0].content


async def test_movement_timeout_stops_once_and_never_reissues_pan():
    calls = []

    async def fail(action, *args):
        calls.append(action)
        if action == "AbsoluteMove":
            raise VisionError("timeout")

    async with Camera(PAIRED) as cam:
        cam.absolute = cam.relative = Limits(-1, 1, -1, 1)
        cam._ptz = fail
        with pytest.raises(VisionError):
            await cam.nudge(Position(0.98, 0), Position(0.05, 0))
        assert not cam.move_attempted and not calls
        with pytest.raises(VisionError, match="timeout"):
            await cam.goto(SIDE)
        assert calls == ["AbsoluteMove", "Stop"]


async def test_settling_requires_confirmed_arrival_and_two_idle_readings(monkeypatch):
    readings = iter([(HOME, True), (SIDE, False), (SIDE, True), (SIDE, True)])
    seen = []

    async def status():
        p = next(readings)
        seen.append(p)
        return p

    async def tick(*args):
        return

    async with Camera(PAIRED) as cam:
        cam.status = status
        monkeypatch.setattr(asyncio, "sleep", tick)
        assert await cam.settled(SIDE) == SIDE and len(seen) == 4


async def test_invalid_onvif_status_never_allows_capture():
    async def unknown(action):
        return ET.fromstring(
            '<r><Position><PanTilt x="0" y="0"/></Position><MoveStatus><PanTilt>UNKNOWN</PanTilt></MoveStatus></r>'
        )

    async with Camera(PAIRED) as cam:
        cam._ptz = unknown
        with pytest.raises(VisionError, match="停稳"):
            await cam.status()


async def test_idle_stop_during_return_allows_home_but_prevents_inference(rig):
    returning = asyncio.Event()
    finish = asyncio.Event()
    real_goto = rig.lens.goto

    async def go(point):
        if point == HOME:
            returning.set()
            await finish.wait()
        return await real_goto(point)

    rig.lens.goto = go
    task = asyncio.create_task(
        rig.ctrl.observe("二号位", "", "standard", gate=allowed, autonomous=True)
    )
    await asyncio.wait_for(returning.wait(), 2)
    rig.ctrl.switch_idle(False)
    finish.set()
    with pytest.raises(VisionError):
        await asyncio.wait_for(task, 2)
    assert rig.ctrl.available and not rig.ctrl.idle_allowed
    assert rig.lens.events == ["prepare", SIDE, "frame", HOME]
