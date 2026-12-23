"""No live camera, model, outbound messaging or real identities are used here."""

import json
from dataclasses import replace
from time import monotonic

import pytest
from astrbot_plugin_ptz_vision.camera import Position
from astrbot_plugin_ptz_vision.companion import IDLE_QUESTION, Arrival
from astrbot_plugin_ptz_vision.device import VisionError
from astrbot_plugin_ptz_vision.presets import Presets, View
from astrbot_plugin_ptz_vision.vision import IDLE_RULES
from test_vision import HOME, PAIRED, SIDE, VIEWS
from test_vision import rig as rig

pytestmark = pytest.mark.asyncio
DEFAULT = "【无重点】无人。"
KEY = "【电脑前】一人坐在电脑前。"
OTHER = "【看书】一个人正在读书。"
DAILY = "【日常】一个人清醒地站在桌旁。"
GROUP = ("city", "甲")
LOCAL = Presets(PAIRED.fingerprint, tuple(replace(v, city="甲") for v in VIEWS.views))


def local(rig, *, people=False):
    LOCAL.store(rig.folder)
    rig.ctrl.config.update(
        same_city_fallback=True, people_enabled=people, return_boost=True
    )
    rig.host.state.update(
        daily_limit=100,
        daily_used=9,
        share_channel_available=True,
        unanswered_paused=False,
    )
    rig.host.choice = "一号位"
    rig.host.observation = DEFAULT
    rig.link._bind_history(rig.host.rec, LOCAL)
    if people:
        rig.host.expected_names = ["一号位"]


def event(rig, gap=3601, age=0):
    return Arrival(rig.host.rec, LOCAL, monotonic() - age, gap)


async def test_explicit_grouping_edit_legacy_and_route(rig):
    assert VIEWS.route("一号位", same_city=True) == (VIEWS.views[0],)
    saved = json.loads((rig.folder / "positions.json").read_text("utf8"))
    for v in saved["views"]:
        del v["city"]
    (rig.folder / "positions.json").write_text(json.dumps(saved), encoding="utf8")
    assert rig.ctrl.setup()[1] == VIEWS
    for name in ["一号位", "二号位"]:
        await rig.ctrl.manage(
            "edit",
            name,
            revision=rig.ctrl.setup()[1].revision,
            name=name,
            idle=True,
            city="甲",
        )
    revised = rig.ctrl.setup()[1]
    assert [v.name for v in revised.route("二号位", same_city=True)] == [
        "二号位",
        "一号位",
    ]
    await rig.ctrl.manage(
        "edit", "二号位", revision=revised.revision, name="新名字", idle=True
    )
    assert rig.ctrl.setup()[1].get("新名字").city == "甲"
    assert not rig.lens.events
    with pytest.raises(VisionError):
        await rig.ctrl.manage(
            "edit",
            "一号位",
            revision=rig.ctrl.setup()[1].revision,
            name="一号位",
            idle=True,
            city="<x>",
        )
    assert len(revised.route("一号位", same_city=False)) == 1
    with pytest.raises(VisionError):
        revised.route("私聊位", same_city=True)


@pytest.mark.parametrize("key_at", [0, 1, 2, None])
async def test_route_exhausts_distinct_same_city_and_first_key_wins(rig, key_at):
    local(rig)
    last = Position(0.3, 0.2)
    views = Presets(
        PAIRED.fingerprint,
        (
            *LOCAL.views,
            View("异地", Position(0.9, 0), True, "乙"),
            View("未标记", Position(0.8, 0.1), True),
            View("相同方向", Position(-0.499, 0), True, "甲"),
            View("三号位", last, True, "甲"),
        ),
    )
    views.store(rig.folder)
    rig.host.expected_names = [v.name for v in views.views if v.idle]
    rig.host.frames = (
        [DEFAULT] * 3 if key_at is None else [DEFAULT] * key_at + [KEY, OTHER]
    )
    await rig.link._cycle()
    n = 3 if key_at is None else key_at + 1
    assert len(rig.host.choices) == 1
    assert rig.lens.events.count("frame") == n and rig.lens.point == HOME
    assert [e for e in rig.lens.events if isinstance(e, Position)] == [
        SIDE,
        HOME,
        last,
        HOME,
    ][: 2 * (n - 1)]
    assert len(rig.host.signals) == int(key_at is not None)
    assert IDLE_RULES in rig.host.vision_system and len(IDLE_QUESTION) <= 160
    stats = rig.link.activity.counts
    assert (
        stats["timed_choices"],
        stats["view_rounds"],
        stats["timed_views"],
        stats["extra_views"],
    ) == (1, 1, n, n - 1)
    assert stats["empty_rounds"] == int(key_at is None)
    assert rig.link.empty_streaks.get(GROUP, 0) == int(key_at is None)
    if key_at is not None:
        assert "游戏" in rig.host.signals[0]["summary"]
        assert rig.link.recent[0].name == ["一号位", "二号位", "三号位"][key_at]


@pytest.mark.parametrize(
    "first",
    [
        "【不打扰】",
        "【不打扰】不应保留这个内容",
        "【日常】疑似睡着。",
        "【电脑前】电脑前无人。",
        "【无重点】无人，但有一人坐着。",
        "【无重点】两人。",
        "【无重点】看不清人物。",
        "【无重点】可能有人。",
        "【无重点】无人。【电脑前】",
        "【未知】无",
        "无法确认",
        "NO_IMAGE",
        "【日常】没有人。",
    ],
)
async def test_ambiguous_or_sensitive_stops_without_fallback_or_incentive(rig, first):
    local(rig, people=True)
    rig.link.empty_streaks[GROUP] = 3
    rig.host.frames = [first, KEY]
    await rig.link._cycle(arrival=event(rig))
    assert rig.lens.events.count("frame") == 1 and not rig.host.signals
    assert not rig.link.recent and rig.link.activity.counts["empty_rounds"] == 0


@pytest.mark.parametrize("entry", [False, True])
async def test_ordinary_activity_does_not_hide_better_second_topic(rig, entry):
    local(rig, people=entry)
    rig.host.frames = [DAILY, OTHER]
    await rig.link._cycle(arrival=event(rig) if entry else None)
    assert rig.lens.events.count("frame") == 2
    assert len(rig.host.signals) == 1 and "书" in rig.host.signals[0]["summary"]
    assert rig.host.signals[0]["urgency"] == "ambient"


@pytest.mark.parametrize(
    "reason", ["private", "quiet", "revision", "turn", "revoke", "failure", "disable"]
)
async def test_interrupt_does_not_chase_or_submit_or_count_as_empty(
    rig, monkeypatch, reason
):
    local(rig)
    original = rig.ctrl.observe

    async def first(*args, **kwargs):
        obs = await original(*args, **kwargs)
        if reason == "private":
            rig.ctrl.last_private = monotonic()
        if reason == "quiet":
            rig.host.state["quiet_hours_active"] = True
        if reason == "revision":
            VIEWS.store(rig.folder)
        if reason == "turn":
            rig.lens.point = Position(0.5, 0.2)
        if reason == "revoke":
            rig.host.rec["authorization_version"] = "v2"
        if reason == "disable":
            rig.ctrl.config["same_city_fallback"] = False
        if reason == "failure":
            raise VisionError("failed")
        return obs

    monkeypatch.setattr(rig.ctrl, "observe", first)
    rig.host.frames = [DEFAULT, KEY]
    await rig.link._cycle()
    assert rig.lens.events.count("frame") == 1 and SIDE not in rig.lens.events
    assert not rig.host.signals and not rig.link.empty_streaks


async def test_private_look_never_branches_or_classifies(rig):
    local(rig)

    async def allow():
        return True

    await rig.ctrl.observe("一号位", "只看这里", "standard", gate=allow)
    assert (
        rig.lens.events.count("frame") == 1 and IDLE_RULES not in rig.host.vision_system
    )
    assert not rig.host.signals and not rig.link.empty_streaks


@pytest.mark.parametrize(
    ("streak", "gap", "kind", "eligible"),
    [
        (2, 3600, KEY, False),
        (3, 3599, KEY, False),
        (3, 3600, KEY, True),
        (5, 8000, DAILY, True),
        (2, 8000, DAILY, False),
        (4, 8000, "【值得分享】窗外有彩虹。", False),
        (3, 3600, DEFAULT, False),
    ],
)
async def test_only_confirmed_new_person_after_both_thresholds_can_prioritize(
    rig, streak, gap, kind, eligible
):
    local(rig, people=True)
    rig.link.empty_streaks[GROUP] = streak
    rig.host.frames = [kind, DEFAULT]
    await rig.link._cycle(arrival=event(rig, gap=gap))
    assert rig.link.next_check == 0 and rig.host.choices == [["一号位"]]
    assert rig.lens.events.count("frame") == (2 if kind in (DAILY, DEFAULT) else 1)
    assert rig.link.activity.counts["boosted"] == int(eligible)
    if kind == DEFAULT or (kind == DAILY and not eligible):
        assert not rig.host.signals
        assert rig.link.empty_streaks[GROUP] == streak + 1
    else:
        (sig,) = rig.host.signals
        assert sig["urgency"] == ("timely" if eligible else "ambient")
        assert (
            sig["purpose"] == "chat"
            and sig["ttl_seconds"] == 600
            and "user_explicit" not in sig
        )
        assert "回来" not in sig["summary"] and "人形" not in sig["summary"]
        assert not rig.link.empty_streaks


async def test_real_decision_flow_three_empty_rounds_then_entry_at_second_view(rig):
    local(rig)
    for n in range(3):
        await rig.link._cycle()
        assert rig.link.empty_streaks[GROUP] == n + 1
    assert rig.lens.events.count("frame") == 6
    rig.ctrl.config["people_enabled"] = True
    rig.host.expected_names = ["一号位"]
    rig.host.frames = [DEFAULT, KEY]
    previous = rig.link.next_check
    rig.ctrl.ignore_entries_until = 0
    now = monotonic()
    rig.link.latch.online_since = now - 3600
    rig.link.latch.last_pull = now - 1
    rig.link._on_flags([True, True], rig.host.rec, LOCAL)
    assert rig.link.job
    await rig.link.job
    assert rig.link.next_check == previous and not rig.link.empty_streaks
    assert rig.host.signals[0]["urgency"] == "timely"
    assert len(rig.host.signals) == 1 and rig.lens.events.count("frame") == 8
    assert rig.lens.point == HOME
    assert rig.link.activity.counts["entry_views"] == 2
    assert rig.link.activity.counts["entry_choices"] == 1


@pytest.mark.parametrize(
    "block",
    [
        "unanswered",
        "no-share",
        "exhausted",
        "no-policy",
        "other-group",
        "disabled",
        "denied",
        "sleep",
        "quiet",
        "busy",
        "recent",
        "opt-out",
    ],
)
async def test_bonus_never_weakens_policy_or_crosses_groups(rig, block):
    local(rig, people=True)
    rig.link.empty_streaks[("city", "乙") if block == "other-group" else GROUP] = 4
    state = rig.host.state
    if block == "unanswered":
        state["unanswered_paused"] = True
    if block == "no-share":
        state["share_channel_available"] = False
    if block == "exhausted":
        state["daily_used"] = 100
    if block == "no-policy":
        del state["unanswered_paused"]
    if block == "disabled":
        rig.ctrl.config["return_boost"] = False
    if block == "denied":
        state["proactive_denied"] = True
    if block == "sleep":
        rig.host.sleep = "sleeping"
    if block == "quiet":
        state["quiet_hours_active"] = True
    if block == "busy":
        state["foreground_busy"] = True
    if block == "recent":
        state["minutes_since_last_user_msg"] = 1
    if block == "opt-out":
        rig.ctrl.config["share_interesting"] = False
    rig.host.observation = DAILY
    await rig.link._cycle(arrival=event(rig))
    assert not rig.host.signals and rig.link.activity.counts["boosted"] == 0


async def test_bonus_respects_dedup_and_never_retries_same_family_at_another_view(rig):
    local(rig, people=True)
    rig.host.observation = KEY
    await rig.link._cycle(arrival=event(rig))
    rig.link.empty_streaks[GROUP] = 5
    await rig.link._cycle(arrival=event(rig))
    assert rig.lens.events.count("frame") == 2 and len(rig.host.signals) == 1
    assert (
        rig.link.activity.counts["deduplicated"] == 1
        and rig.link.activity.counts["boosted"] == 0
    )


async def test_panel_trace_fixed_labels_only_and_forget_resets_group(rig):
    local(rig, people=True)
    rig.link.empty_streaks[GROUP] = 3
    rig.host.frames = [DEFAULT, KEY]
    await rig.link._cycle(arrival=event(rig))
    assert rig.link.trace == [
        "人形触发",
        "首看 一号位",
        "无重点",
        "补看 二号位",
        "找到话题",
        "已优先接收，等待陪伴插件判断",
    ]
    assert not any(KEY.split("】")[1] in step for step in rig.link.trace)
    assert "一号位" not in rig.link.activity.path.read_text("utf8")
    rig.link.forget()
    assert not rig.link.trace and not rig.link.empty_streaks and not rig.link.recent
    assert rig.link.activity.counts["entry_choices"] == 1


async def test_new_policy_thresholds_control_priority(rig):
    local(rig, people=True)
    rig.ctrl.config.update(empty_rounds_before_boost=4, person_silence_minutes=120)
    rig.host.observation = KEY
    rig.link.empty_streaks[GROUP] = 4
    await rig.link._cycle(arrival=event(rig, gap=7199))
    assert rig.host.signals[-1]["urgency"] == "ambient"
    rig.host.observation = OTHER
    rig.link.empty_streaks[GROUP] = 4
    await rig.link._cycle(arrival=event(rig, gap=7200))
    assert rig.host.signals[-1]["urgency"] == "timely"


async def test_multi_view_timed_observation_never_raises_priority_on_its_own(rig):
    local(rig)
    rig.ctrl.config.update(people_enabled=True)
    rig.link.empty_streaks[GROUP] = 10
    rig.link.latch.online_since = monotonic() - 10000
    rig.link.latch.last_pull = monotonic()
    rig.host.choice = "二号位"
    rig.host.frames = [DEFAULT, OTHER]
    await rig.link._cycle()
    assert rig.host.signals[-1]["urgency"] == "ambient"
    assert rig.link.trace[1:4] == ["首看 二号位", "无重点", "补看 一号位"]
    assert rig.lens.point == HOME and not rig.link.empty_streaks


async def test_no_boost_when_permission_changes_even_with_same_coordinates(rig):
    local(rig, people=True)
    rig.link.empty_streaks[GROUP] = 9
    rig.host.rec["authorization_version"] = "replacement"
    rig.host.observation = KEY
    await rig.link._cycle(arrival=event(rig))
    assert rig.host.signals[-1]["urgency"] == "ambient"
    assert rig.link.latch.online_since is None
