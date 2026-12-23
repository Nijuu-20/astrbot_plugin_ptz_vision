"""CEP v2 integration. Only the public extension facade crosses the plugin boundary."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from time import monotonic

from .controller import Controller, Observation, now_text
from .device import PLUGIN_ID, VisionError

HOST = "astrbot_plugin_private_companion"
READ = "role_context.read"
SIGNAL = "proactive.signal"
MAX_AGE = 900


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
        self.next_check = monotonic() + 60
        self.last_signal = ""
        self.sent_at = 0.0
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

    def due(self):
        return (
            self.ctrl.idle_allowed
            and self.token
            and self.ctrl.provider
            and monotonic() >= self.next_check
            and monotonic() - self.ctrl.last_private >= self.idle_seconds
            and not self.ctrl.busy_kind
            and (self.job is None or self.job.done())
        )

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

    async def _idle_block(self, receipt: dict) -> str:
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
        async with asyncio.timeout(6):
            snap = await self.api.get_role_context_snapshot(
                **self._args(receipt), purpose="chat"
            )
        if (
            not isinstance(snap, dict)
            or snap.get("schema") != "companion.role-context-snapshot.v1"
        ):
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
        return ""

    async def _choose(self, names: list[str]) -> str:
        """A separate tool-free call chooses a name or declines. No ambient image input."""
        data = {
            "北京时间": now_text(),
            "可选位置": names,
            "上次观察位置": self.last_choice or "无",
            "上次取景时间": self.ctrl.last or "无",
        }
        async with asyncio.timeout(30):
            res = await self.ctrl.context.llm_generate(
                chat_provider_id=self.ctrl.provider,
                contexts=[],
                tools=None,
                request_max_retries=1,
                system_prompt=(
                    "现在是你的空闲时间。你可以出于好奇主动看一眼身边的环境，"
                    "也可以选择不看。刚看过时不必反复看，可以换一个视角。"
                    "只输出一个可选位置的完整名称，或者输出“不看”。不要解释。"
                ),
                prompt=json.dumps(data, ensure_ascii=False),
            )
        name = (res.completion_text or "").strip().strip('“”"')
        return name if name in names else ""

    async def _cycle(self):
        if not self.ctrl.idle_allowed:
            return
        self.ctrl.idle_notice = "正在确认空闲状态"
        try:
            rec = await self.receipt()
            if reason := await self._idle_block(rec):
                self.ctrl.idle_notice = reason
                return
            presets = self.ctrl.setup()[1]
            names = [v.name for v in presets.views if v.idle]
            if not names:
                self.ctrl.idle_notice = "没有可主动观察的位置"
                return
            self.next_check = monotonic() + 60 * max(
                1, min(1440, int(self.ctrl.config.get("consider_minutes", 20)))
            )
            self.ctrl.idle_notice = "正在选择是否观察"
            choice = await self._choose(names)
            if not choice:
                self.ctrl.idle_notice = "这次选择不看"
                return
            if self.ctrl.setup()[1] != presets:
                return

            async def gate():
                return await self._idle(rec)

            self.ctrl.idle_notice = "正在观察"
            question = (
                "只描述最明显的景物、光线、人物姿势和手中物体。描述可见动作，不猜身份、意图或持续时间，不提个人信息。"
                "若有明显、少见且适合私聊分享的非隐私景象，比如彩虹，在开头加【值得分享】。"
                "普通室内、人物活动、可见文字和不确定的情况不要加标记。"
            )
            result = await self.ctrl.observe(
                choice, question, "standard", gate=gate, autonomous=True
            )
            self.last_choice = choice
            interesting = result.text.startswith("【值得分享】")
            clean = result.text.removeprefix("【值得分享】").strip()
            if not clean or not await gate():
                return
            obs = Observation(result.name, result.time, clean, result.noted)
            self._remember(obs, rec["authorization_version"])
            self.ctrl.idle_notice = "已观察，仅供私聊短时参考"
            if (
                interesting
                and self.ctrl.config.get("share_interesting") is True
                and SIGNAL in rec["capabilities"]
            ):
                await self._offer(rec, obs)
        except VisionError as e:
            self.ctrl.idle_notice = str(e)
        except Exception:
            self.ctrl.idle_notice = "本轮空闲观察已跳过"

    async def _offer(self, receipt, obs: Observation):
        # This method never sends QQ messages. Only the host may initiate contact.
        key = hashlib.sha256((obs.name + "|" + obs.text).encode()).hexdigest()[:20]
        if (
            key == self.last_signal and monotonic() - self.sent_at < 3600
        ) or not await self._idle(receipt):
            return
        async with asyncio.timeout(8):
            result = await self.api.submit_proactive_signal(
                "vision-" + key + "-" + obs.time[-8:].replace(":", ""),
                **self._args(receipt),
                source_plugin=PLUGIN_ID,
                purpose="chat",
                summary=obs.material(),
                urgency="ambient",
                ttl_seconds=600,
            )
        if result.get("accepted") is True:
            self.ctrl.idle_notice = "已将文字交给陪伴插件判断"
            self.last_signal = key
            self.sent_at = monotonic()
        else:
            self.ctrl.idle_notice = "已观察，陪伴插件本次未接收主动素材"
