"""CEP v2 integration. Only the public extension facade crosses the plugin boundary."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from time import monotonic

from .activity import Activity
from .controller import Controller, Observation, now_text
from .device import PLUGIN_ID, Rejected, Unsupported, VisionError
from .people import EntryLatch, PeopleFeed
from .presets import Presets

HOST = "astrbot_plugin_private_companion"
READ = "role_context.read"
SIGNAL = "proactive.signal"
MAX_AGE = 900
IDLE_QUESTION = (
    "按空闲观察规则，只使用一个标记。先排除不宜打扰的情况。"
    "确认一人清醒时选最具体的活动，其余普通活动标【日常】。"
    "确认无人且没有罕见景象才标【无重点】。不读文字，不确定就标【不打扰】。"
)
SCENERY = "值得分享"
EMPTY = "无重点"
ORDINARY = "日常"
STOP = "不打扰"
NO_TOPIC = re.compile(
    r"闭着?眼|闭目|睡着|熟睡|入睡|睡觉|睡眠|睡了|睡去|打盹|打瞌睡|私密|隐私|裸露|换衣|洗澡|多人|"
    r"[两二三四五六七八九几2-9](?:位|名|个)?人|另一个人|不确定|疑似|看不清(?:人|主体|画面)|"
    r"模糊不清|被遮挡|画面太暗|无法判断|无法确认|可能有人|好像有人"
)
NO_SUBJECT = re.compile(
    r"无人|没(?:有|看到|看见|见到)?人|未见人|空无一人|未发现人|无法确认是否有人|"
    r"(?:屏幕|照片|海报|电视)(?:上|中|里)(?:的|有|显示)?(?:一位|一个)?人"
)
PERSON = re.compile(
    r"(?:有|一|个|位|名)人|人(?:在|坐|站|躺|正)|一(?:位|名|个)(?:男子|女子|男生|女生)"
)
# Only local conversation ideas, never a model's description of a person, enter
# the proactive queue. Related cues share a cooldown across both camera views.
TOPICS = {
    "电脑前": (
        "computer",
        ("这会儿是在打游戏，还是在忙什么活儿呀？", "在忙什么呀，还是开了局游戏？"),
    ),
    "手柄": ("computer", ("在玩什么游戏呀？", "今天挑了哪款游戏玩呀？")),
    "卧床": (
        "rest",
        ("想打个盹儿，还是刷会儿手机呀？", "是想眯一会儿，还是打算玩会儿手机？"),
    ),
    "卧床看手机": ("rest", ("刷到什么好玩的没？", "手机上有什么有意思的呀？")),
    "看书": ("reading", ("在看什么书呀？", "读到什么有意思的地方了？")),
    "用餐": ("meal", ("在吃什么好吃的呀？", "这顿最喜欢哪一口呀？")),
    ORDINARY: (
        "hello",
        ("这会儿想歇一歇，还是手头有事在忙呀？", "今天有什么想和我聊聊的吗？"),
    ),
}


@dataclass(frozen=True)
class Arrival:
    receipt: dict
    presets: Presets
    seen_at: float
    quiet_seconds: float


def idle_observation(result: Observation) -> tuple[str, Observation]:
    """Only explicit, unambiguous, safe classifications may advance the route."""
    label, sep, text = result.text.partition("】")
    if not sep or not label.startswith("【"):
        if NO_TOPIC.search(result.text) or "【" in result.text or "】" in result.text:
            return STOP, replace(result, text="")
        return "", result
    cue = label[1:]
    text = text.strip()
    if (
        (cue not in TOPICS and cue not in (SCENERY, EMPTY))
        or (not text and cue != EMPTY)
        or "【" in text
        or "】" in text
        or NO_TOPIC.search(text)
        or (cue in TOPICS and (NO_SUBJECT.search(text) or not PERSON.search(text)))
        or (cue in (SCENERY, EMPTY) and PERSON.search(NO_SUBJECT.sub("", text)))
        or (cue == EMPTY and text and not NO_SUBJECT.search(text))
    ):
        return STOP, replace(result, text="")
    return cue, replace(result, text=text)


def opening(cue: str, obs: Observation, index: int) -> str:
    """Offer a question as optional chat material, not a command or a sighting claim."""
    if cue == SCENERY:
        return (
            "想随口问问对方有没有也注意到这个景物。开场只用一个带景物名字的简短问句，"
            "不铺垫、不播报画面。以下仅为背景。" + obs.material()
        )
    questions = TOPICS[cue][1]
    idea = questions[index % len(questions)]
    return (
        f"想随口问的一句话「{idea}」"
        "只是好奇，不确定对方此刻在做什么。适合聊时用自己的口吻直接问一句，"
        "不描述画面、位置或观察过程，不连问、不查岗。已聊过或不宜打扰就略过。"
    )


class Companion:
    def __init__(self, plugin, controller: Controller):
        self.plugin = plugin
        self.ctrl = controller
        self.api = None
        self.token = ""
        self.registration = ""
        self.recent: tuple[Observation, str] | None = None
        self._expiry: asyncio.TimerHandle | None = None
        self.job = None
        self.feed_job = None
        self.latch = EntryLatch()
        self.empty_streaks: dict[tuple[str, str], int] = {}
        self._scope = None
        self.activity = Activity(self.ctrl.folder)
        self.trace: list[str] = []
        self.feed_state = "未连接"
        self.entry_notice = ""
        self._auth_failed = False
        self.next_check = monotonic() + 60
        self._offers: dict[str, tuple[float, int]] = {}
        self.last_choice = ""
        self.state = "等待陪伴插件"

    def _host(self):
        star = self.ctrl.context.get_registered_star(HOST)
        if (
            star
            and star.activated
            and (getattr(star, "root_dir_name", None) or star.name) == HOST
        ):
            return getattr(star.star_cls, "extension_api", None)
        return None

    def attach(self):
        """Register once per active host instance, including either hot-reload order."""
        api = self._host()
        if self.api is api and self.token:
            return
        self.detach()
        if api is None or self.ctrl.closed:
            return
        try:
            caps = api.capabilities()
            if (
                caps.get("cep") != "cep.v2"
                or caps.get("readonly_context") != "companion.readonly-context.v1"
                or not callable(getattr(api, "get_extension_target", None))
                or not api.negotiate_cep(
                    client_versions=("cep.v2",),
                    required_primitives=("register_extension", "context_providers"),
                ).get("ok")
            ):
                self.state = "陪伴接口版本不匹配"
                return
            self.api = api
            requested = [READ]
            if self.ctrl.config.get("share_interesting") is True:
                if caps.get("external_proactive") != "companion.external-proactive.v1":
                    raise VisionError("陪伴插件不支持主动素材。")
                requested.append(SIGNAL)
            self.token = api.register_extension(
                PLUGIN_ID,
                plugin_id=PLUGIN_ID,
                plugin=self.plugin,
                capabilities=tuple(requested),
                is_active=lambda: not self.ctrl.closed,
            )
            self.registration = api.register_context_provider(
                PLUGIN_ID,
                get_context=self.get_context,
                poll_proactive=self.poll,
                timeout_seconds=2,
                is_active=lambda: self.ctrl.available,
            )
            self.state = "已连接"
        except Exception:
            self.detach()
            self.state = "陪伴扩展注册失败"

    def detach(self):
        if self.job and not self.job.done() and not self.job.cancelling():
            self.job.cancel()
        self.forget()
        if self.api is not None:
            for method, value in (
                ("unregister_context_provider", self.registration),
                ("unregister_extension", self.token),
            ):
                if value:
                    try:
                        getattr(self.api, method)(value)
                    except Exception:
                        pass
        self.api = None
        self.registration = self.token = ""
        self.state = "等待陪伴插件"

    def forget(self):
        self._clear_digest()
        self.last_choice = ""
        self.activity.clear()
        self.trace = []
        self.empty_streaks.clear()
        self._scope = None
        self.latch = EntryLatch()
        if (
            self.feed_job
            and not self.feed_job.done()
            and not self.feed_job.cancelling()
        ):
            self.feed_job.cancel()
        self.entry_notice = ""
        self.feed_state = "未连接"

    def _clear_digest(self):
        self.recent = None
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None

    def _remember(self, obs: Observation, version: str):
        """Drop stale material even when no one opens a conversation."""
        self._clear_digest()
        remaining = MAX_AGE - (monotonic() - obs.noted)
        if remaining > 0:
            self.recent = (obs, version)
            self._expiry = asyncio.get_running_loop().call_later(
                remaining, self._clear_digest
            )

    def _receipt(self) -> dict:
        if not self.token or self._host() is not self.api:
            return {}
        b = self.ctrl.binding
        if not b.ready:
            return {}
        rec = self.api.get_extension_target(
            extension_id=PLUGIN_ID,
            extension_token=self.token,
            user_id=b.owner,
            account_id=b.account,
        )
        if (
            not isinstance(rec, dict)
            or not b.matches(rec)
            or READ not in rec.get("capabilities", ())
        ):
            return {}
        return rec

    async def receipt(self) -> dict:
        try:
            async with asyncio.timeout(3):
                return await asyncio.to_thread(self._receipt)
        except Exception:
            return {}

    def _matches(self, req: dict, receipt: dict, scope: str) -> bool:
        if not isinstance(req, dict):
            return False
        ctx = req.get("context")
        return bool(
            receipt
            and scope == "private"
            and req.get("scope") == "private"
            and req.get("role_id") == receipt["role_id"]
            and req.get("user_id", receipt["user_id"]) == receipt["user_id"]
            and getattr(ctx, "key", None) == receipt["window_id"]
        )

    def _args(self, receipt: dict) -> dict:
        return dict(
            extension_id=PLUGIN_ID,
            extension_token=self.token,
            **{
                k: receipt[k]
                for k in (
                    "user_id",
                    "role_id",
                    "account_id",
                    "window_id",
                    "authorization_version",
                )
            },
        )

    async def get_context(self, req, *, scope=""):
        """Expose only a fresh owner-private text digest, never the image."""
        if not self.ctrl.idle_allowed or not self.recent or scope != "private":
            return None
        recent, version = self.recent
        if monotonic() - recent.noted > MAX_AGE:
            self._clear_digest()
            return None
        receipt = await self.receipt()
        if (
            not self._matches(req, receipt, scope)
            or receipt["authorization_version"] != version
            or not self.ctrl.idle_allowed
            or self.recent != (recent, version)
        ):
            return None
        return "先前观察，可能已变化，询问现在时应重新取景。" + recent.material()

    async def poll(self, req, *, scope=""):
        """Join the host's private idle cycle without blocking its scheduler."""
        if scope != "private" or not self.due():
            return
        receipt = await self.receipt()
        if self._matches(req, receipt, scope):
            self.start_if_due()

    def _ready(self):
        return (
            self.ctrl.idle_allowed
            and self.token
            and self.ctrl.provider
            and monotonic() - self.ctrl.last_private >= self.idle_seconds
            and not self.ctrl.busy_kind
            and (self.job is None or self.job.done())
        )

    def due(self):
        return self._ready() and monotonic() >= self.next_check

    @property
    def people_enabled(self):
        return self.ctrl.config.get("people_enabled") is True

    @property
    def rearm_seconds(self):
        return max(15, min(900, int(self.ctrl.config.get("person_rearm_seconds", 60))))

    @property
    def same_city(self):
        return self.ctrl.config.get("same_city_fallback") is True

    @property
    def boost_enabled(self):
        return self.people_enabled and self.ctrl.config.get("return_boost") is True

    @property
    def empty_threshold(self):
        return max(
            2, min(100, int(self.ctrl.config.get("empty_rounds_before_boost", 3)))
        )

    @property
    def quiet_minutes(self):
        return max(
            5, min(1440, int(self.ctrl.config.get("person_silence_minutes", 60)))
        )

    def group_key(self, view):
        return (
            ("city", view.city) if self.same_city and view.city else ("view", view.name)
        )

    def _bind_history(self, rec, presets):
        scope = (
            rec["authorization_version"],
            rec["window_id"],
            presets.revision,
            self.same_city,
        )
        if self._scope != scope:
            self.empty_streaks.clear()
            self.latch.offline()
            self._scope = scope

    def _listen_allowed(self):
        return (
            self.people_enabled
            and self.ctrl.idle_allowed
            and self.token
            and self.ctrl.provider
        )

    def ensure_feed(self):
        """One cancellable subscription, independent of the periodic timer."""
        if not self._listen_allowed() or self._auth_failed:
            return
        if self.feed_job is None or self.feed_job.done():
            self.feed_job = asyncio.create_task(self._listen(), name="ptz-vision-onvif")

    async def _listen(self):
        retry = 5
        while self._listen_allowed():
            try:
                rec = await self.receipt()
                if not rec:
                    self.latch.offline()
                    self.feed_state = "等待私聊授权"
                    await asyncio.sleep(15)
                    continue
                device, presets = self.ctrl.setup()
                self._bind_history(rec, presets)
                if not any(v.idle for v in presets.views):
                    self.latch.offline()
                    self.feed_state = "没有授权位置"
                    await asyncio.sleep(15)
                    continue
                self.feed_state = "正在订阅"
                async with PeopleFeed(device) as feed:
                    await feed.subscribe()
                    self.feed_state = "已订阅"
                    validate_at = monotonic() + 12
                    while self._listen_allowed() and monotonic() < feed.expires:
                        tick = monotonic()
                        flags = await feed.pull()
                        if not self._listen_allowed():
                            return
                        if monotonic() >= validate_at:
                            if (
                                await self.receipt() != rec
                                or self.ctrl.setup()[1] != presets
                            ):
                                self.latch.offline()
                                break
                            validate_at = monotonic() + 12
                        retry = 5
                        self._on_flags(flags, rec, presets)
                        # Some V5 firmware returns true immediately on every pull.
                        await asyncio.sleep(max(0, 1.5 - (monotonic() - tick)))
                await asyncio.sleep(0.5)
            except Rejected:
                self.latch.offline()
                self._auth_failed = True
                self.feed_state = "认证失败，检查配对后重载"
                return
            except Exception as exc:
                self.latch.offline()
                self.feed_state = (
                    "事件接口暂不可用，稍后重连"
                    if isinstance(exc, Unsupported)
                    else "事件连接中断，稍后重连"
                )
                await asyncio.sleep(retry)
                retry = min(120, retry * 2)

    def _on_flags(self, flags, receipt, presets):
        now = monotonic()
        quiet_seconds = self.latch.silence(now)
        if not self._listen_allowed() or not self.latch.update(
            flags, now, self.rearm_seconds
        ):
            return
        self.activity.bump("entries")
        if not self._ready() or now < self.ctrl.ignore_entries_until:
            self.entry_notice = "镜头忙碌、刚转动或尚未空闲，已跳过"
            return
        self.job = asyncio.create_task(
            self._cycle(arrival=Arrival(receipt, presets, now, quiet_seconds)),
            name="ptz-vision-arrival",
        )

    async def refresh_delivery(self):
        self.activity.bump()
        if not self.activity.pending:
            return
        rec = await self.receipt()
        if (
            self.ctrl.idle_allowed
            and rec
            and SIGNAL in rec["capabilities"]
            and self.ctrl.config.get("share_interesting") is True
        ):
            await self.activity.refresh(self.api, self._args(rec))
        else:
            self.activity.clear()

    @property
    def idle_seconds(self) -> float:
        return 60 * max(
            1, min(1440, int(self.ctrl.config.get("idle_after_minutes", 10)))
        )

    @property
    def minutes_to_check(self) -> int:
        """Estimated earliest next evaluation, still subject to host policy."""
        when = max(self.next_check, self.ctrl.last_private + self.idle_seconds)
        return max(0, math.ceil((when - monotonic()) / 60))

    def start_if_due(self):
        if self.due():
            self.next_check = monotonic() + 120
            self.job = asyncio.create_task(self._cycle(), name="ptz-vision-idle")

    async def _idle(self, receipt: dict) -> bool:
        return not await self._idle_block(receipt)

    async def policy(self, receipt: dict):
        """Read quota and availability separately from permission to observe."""
        async with asyncio.timeout(6):
            snap = await self.api.get_role_context_snapshot(
                **self._args(receipt), purpose="chat"
            )
        if (
            isinstance(snap, dict)
            and snap.get("schema") == "companion.role-context-snapshot.v1"
        ):
            self.activity.policy(snap.get("proactive_status") or {})
            return snap
        return None

    async def _idle_block(self, receipt: dict, *, checked: dict | None = None) -> str:
        """Report one reason, never the private snapshot itself."""
        if (
            not self.ctrl.idle_allowed
            or self.api is None
            or not receipt
            or await self.receipt() != receipt
        ):
            return "等待私聊窗口授权"
        if monotonic() - self.ctrl.last_private < self.idle_seconds:
            return "刚有私聊或镜头操作，暂不观察"
        snap = await self.policy(receipt)
        if not snap:
            return "暂时无法确认陪伴状态"
        state = snap.get("proactive_status") or {}
        sleep = snap.get("sleep_execution") or {}
        mins = state.get("minutes_since_last_user_msg")
        if state.get("quiet_hours_active") is not False:
            return "免打扰时段，暂不观察"
        if sleep.get("state") == "sleeping":
            return "机器人在睡觉，暂不观察"
        if state.get("proactive_denied") is not False:
            return "陪伴小屋当前限制主动活动"
        if state.get("foreground_busy") is not False:
            return "机器人正在忙，暂不观察"
        if (
            not self.ctrl.idle_allowed
            or monotonic() - self.ctrl.last_private < self.idle_seconds
            or (mins is not None and not float(mins) * 60 >= self.idle_seconds)
        ):
            return "等待私聊进入空闲状态"
        if checked is not None:
            checked.update(state)
        return ""

    async def _choose(self, names: list[str], *, arrival: bool = False) -> str:
        """A separate tool-free call chooses a name or declines. No ambient image input."""
        data = {
            "北京时间": now_text(),
            "可选位置": names,
            "上次观察位置": self.last_choice or "无",
            "上次取景时间": self.ctrl.last or "无",
        }
        reason = (
            "当前授权视角刚有一次人形侦测提示，可能误报，无法确认是谁。"
            "只决定要不要从当前授权位开始看。可以不看。"
            if arrival
            else "刚看过时不必反复看，可以换一个视角。"
        )
        async with asyncio.timeout(30):
            res = await self.ctrl.context.llm_generate(
                chat_provider_id=self.ctrl.provider,
                contexts=[],
                tools=None,
                request_max_retries=1,
                system_prompt=(
                    "现在是你的空闲时间。你可以出于好奇主动看一眼身边的环境，"
                    f"也可以选择不看。{reason}"
                    "只输出一个可选位置的完整名称，或者输出“不看”。不要解释。"
                ),
                prompt=json.dumps(data, ensure_ascii=False),
            )
        name = (res.completion_text or "").strip().strip('“”"')
        return name if name in names else ""

    async def _cycle(self, *, arrival: Arrival | None = None):
        """One decision, one bounded route and at most one candidate for the host."""
        if not self.ctrl.idle_allowed:
            return
        from_entry = arrival is not None
        trace = None
        self.ctrl.idle_notice = "正在确认空闲状态"
        try:
            rec = await self.receipt()
            if reason := await self._idle_block(rec):
                self.ctrl.idle_notice = reason
                return
            presets = self.ctrl.setup()[1]
            self._bind_history(rec, presets)
            serial = self.ctrl.serial
            last_private = self.ctrl.last_private
            grouped = self.same_city
            names = [v.name for v in presets.views if v.idle]
            if not names:
                self.ctrl.idle_notice = "没有可主动观察的位置"
                return
            origin = None
            if arrival:
                if (
                    arrival.receipt != rec
                    or arrival.presets != presets
                    or not self._listen_allowed()
                ):
                    self.ctrl.idle_notice = "授权或预设位已经变化"
                    return
                origin = await self.ctrl.manage("position")
                names = [
                    v.name for v in presets.views if v.idle and v.point.near(origin)
                ]
                if len(names) != 1:
                    self.ctrl.idle_notice = "当前方向不对应唯一的授权位"
                    return
                if not await self._idle(rec) or monotonic() - arrival.seen_at > 15:
                    self.ctrl.idle_notice = "查看条件已改变或事件已过期"
                    return
            else:
                self.next_check = monotonic() + 60 * max(
                    1, min(1440, int(self.ctrl.config.get("consider_minutes", 20)))
                )
            self.ctrl.idle_notice = "正在选择是否观察"
            trace = ["人形触发" if from_entry else "定时考虑"]
            self.trace = trace
            self.activity.bump("entry_choices" if from_entry else "timed_choices")
            choice = await self._choose(names, arrival=from_entry)
            if not choice:
                self.activity.bump("declined")
                self.ctrl.idle_notice = "这次选择不看"
                return
            if arrival and monotonic() - arrival.seen_at > 35:
                self.ctrl.idle_notice = "人形事件已过期"
                return

            def unchanged():
                return (
                    (not from_entry or self._listen_allowed())
                    and self.ctrl.serial == serial
                    and self.ctrl.last_private == last_private
                    and self.same_city == grouped
                    and self.ctrl.setup()[1] == presets
                )

            route = presets.route(choice, same_city=grouped)
            if not unchanged():
                self.ctrl.idle_notice = "预设位或授权已改变"
                return
            await self._inspect(route, rec, origin, arrival, trace, unchanged)
        except VisionError as e:
            self.ctrl.idle_notice = str(e)
        except Exception:
            self.ctrl.idle_notice = "本轮空闲观察已跳过"
        finally:
            if trace is self.trace and self.ctrl.idle_allowed:
                trace.append(self.ctrl.idle_notice)
            if from_entry and self.ctrl.idle_allowed:
                self.entry_notice = now_text()[-8:] + " · " + self.ctrl.idle_notice

    async def _inspect(self, route, rec, origin, arrival, trace, unchanged):
        """Only a clear non-topic can advance. Errors and protected scenes end a round."""

        async def gate():
            return unchanged() and await self._idle(rec) and unchanged()

        key = self.group_key(route[0])

        def can_boost():
            return bool(
                arrival
                and self.boost_enabled
                and arrival.quiet_seconds >= self.quiet_minutes * 60
                and self.empty_streaks.get(key, 0) >= self.empty_threshold
                and monotonic() - arrival.seen_at <= 120
            )

        soft = None
        for index, view in enumerate(route):
            trace.append(("补看 " if index else "首看 ") + view.name)
            self.ctrl.idle_notice = (
                f"正在观察第 {index + 1} 个授权位，共 {len(route)} 个"
            )
            result = await self.ctrl.observe(
                view.name,
                IDLE_QUESTION,
                "standard",
                gate=gate,
                autonomous=True,
                in_place=bool(arrival and index == 0),
                expected_origin=origin,
            )
            if origin is None:
                origin = result.origin
            self.last_choice = view.name
            if index:
                self.ctrl.outcome = "人形触发补看" if arrival else "定时补看"
            self.activity.bump(
                "entry_views" if arrival else "timed_views",
                "extra_views" if index else "view_rounds",
            )
            if not await gate():
                self.ctrl.idle_notice = "查看条件已改变，已结束本轮"
                return
            cue, obs = idle_observation(result)
            if not cue or cue == STOP:
                self.activity.bump("stopped")
                self._clear_digest()
                if not cue and obs.text:
                    self._remember(obs, rec["authorization_version"])
                self.activity.material = "不宜打扰或分类不明确，已停止补看"
                self.ctrl.idle_notice = self.activity.material
                return
            if cue not in (EMPTY, ORDINARY):
                trace.append("找到话题")
                break
            trace.append("无重点" if cue == EMPTY else "普通活动")
            if cue == ORDINARY and soft is None:
                soft = obs
        else:
            # An ordinary sighting is a conversation idea only after a long, quiet gap.
            if soft is not None and can_boost():
                cue, obs = ORDINARY, soft
                trace.append("考虑轻问候")
            else:
                self.empty_streaks[key] = self.empty_streaks.get(key, 0) + 1
                self.activity.bump("empty_rounds", "no_topic")
                self._clear_digest()
                if obs.text:
                    self._remember(obs, rec["authorization_version"])
                self.activity.material = f"本轮看完 {len(route)} 个授权位，未见重点"
                self.ctrl.idle_notice = self.activity.material
                return

        prioritize = cue in TOPICS and can_boost()
        self.empty_streaks.pop(key, None)
        self._remember(obs, rec["authorization_version"])
        self.activity.bump("topics")
        self.ctrl.idle_notice = "已观察，仅供私聊短时参考"
        if self.ctrl.config.get("share_interesting") is not True:
            self.activity.material = "主动素材开关已关闭"
        elif SIGNAL not in rec["capabilities"]:
            self.activity.material = "未授权提交主动素材"
        else:
            await self._offer(rec, obs, cue, prioritize=prioritize, unchanged=unchanged)
        self.ctrl.idle_notice = self.activity.material

    async def _offer(
        self, receipt, obs: Observation, cue: str, *, prioritize=False, unchanged=None
    ):
        # This method never sends QQ messages. Only the host may initiate contact.
        family = "scenery" if cue == SCENERY else TOPICS[cue][0]
        last, count = self._offers.get(family, (0.0, 0))
        if count and monotonic() - last < 3600:
            self.activity.bump("deduplicated")
            self.activity.material = "同类话题一小时内已接收"
            return
        state = {}
        if (
            await self._idle_block(receipt, checked=state)
            or (unchanged is not None and not unchanged())
            or self.ctrl.config.get("share_interesting") is not True
            or SIGNAL not in receipt["capabilities"]
            or self.ctrl.last_private > obs.noted
        ):
            self.activity.material = "未提交 · 查看条件已改变"
            return
        urgent = (
            prioritize and self.boost_enabled and self.activity.can_prioritize(state)
        )
        if cue == ORDINARY and not urgent:
            self.activity.material = "当前不适合主动联系，已略过日常问候"
            self.ctrl.idle_notice = self.activity.material
            return
        key = hashlib.sha256((family + "|" + obs.time).encode()).hexdigest()[:20]
        self.activity.bump("submitted")
        try:
            async with asyncio.timeout(8):
                result = await self.api.submit_proactive_signal(
                    "vision-" + key,
                    **self._args(receipt),
                    source_plugin=PLUGIN_ID,
                    purpose="chat",
                    summary=opening(cue, obs, count),
                    urgency="timely" if urgent else "ambient",
                    ttl_seconds=600,
                )
        except Exception:
            result = None
        self.activity.result(result, receipt["authorization_version"], priority=urgent)
        self.ctrl.idle_notice = self.activity.material
        if isinstance(result, dict) and result.get("accepted") is True:
            self._offers[family] = (monotonic(), count + 1)
