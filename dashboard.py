"""Authenticated local controls. No credentials, photos or observation text on this API."""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import asdict
from time import monotonic

from astrbot.api.web import error_response, json_response, request

from .companion import SIGNAL, Companion
from .controller import Controller
from .device import PLUGIN_ID, VisionError


class Panel:
    def __init__(self, ctrl: Controller, link: Companion):
        self.ctrl = ctrl
        self.link = link
        self.guard = secrets.token_urlsafe(24)
        self.routes = [
            (f"/{PLUGIN_ID}/status", self.api_status, ["GET"]),
            (f"/{PLUGIN_ID}/control", self.control, ["POST"]),
        ]

    def register(self):
        for path, handler, methods in self.routes:
            self.ctrl.context.register_web_api(path, handler, methods, "云台视觉控制台")

    def unregister(self):
        current = self.ctrl.context.registered_web_apis
        current[:] = [
            r
            for r in current
            if not any(r[0] == p and r[1] is h for p, h, _ in self.routes)
        ]

    def _authorize(self):
        if (
            self.ctrl.closed
            or not request.username
            or request.username.startswith("api_key:")
            or request.client_host not in ("127.0.0.1", "::1", "::ffff:127.0.0.1")
        ):
            raise VisionError("请在本机登录 AstrBot 管理面板。")

    async def status(self) -> dict:
        c = self.ctrl
        self.link.attach()
        grant = await self.link.receipt()
        capabilities = grant.get("capabilities", [])
        device = None
        presets = None
        issue = ""
        try:
            device, presets = c.setup()
        except VisionError as exc:
            issue = str(exc)
        idle_count = sum(v.idle for v in presets.views) if presets else 0
        provider_ready = bool(c.provider and c.context.get_provider_by_id(c.provider))
        activity = self.link.activity
        activity.bump()
        if grant and c.idle_allowed:
            try:
                async with asyncio.timeout(3):
                    await self.link.policy(grant)
            except Exception:
                activity.quota = ""
        return dict(
            guard=self.guard,
            enabled=c.available and not issue and provider_ready,
            configured=c.config.get("enabled") is True and c.binding.ready,
            paired=c.paired,
            issue=issue,
            paused=c._paused,
            model=device.model if device else "",
            firmware=device.firmware if device else "",
            provider=c.provider,
            provider_ready=provider_ready,
            companion=self.link.state,
            authorized=bool(grant),
            ambient=SIGNAL in capabilities
            and c.config.get("share_interesting") is True,
            auto_ready=bool(grant and c.idle_allowed and idle_count and provider_ready),
            idle_switch=not c._idle_off.exists(),
            idle_config=c.config.get("idle_enabled") is True,
            idle_notice=c.idle_notice,
            person_enabled=self.link.people_enabled,
            person_feed=self.link.feed_state
            if self.link.people_enabled and c.idle_allowed and grant
            else "未开启或未授权",
            person_note=self.link.entry_notice,
            rearm_seconds=self.link.rearm_seconds,
            same_city=self.link.same_city,
            boost=self.link.boost_enabled,
            trace=list(self.link.trace) if grant and c.idle_allowed else [],
            quiet_ready=bool(
                grant
                and c.idle_allowed
                and self.link.boost_enabled
                and self.link.latch.silence(monotonic()) >= self.link.quiet_minutes * 60
            ),
            empty_threshold=self.link.empty_threshold,
            quiet_minutes=self.link.quiet_minutes,
            counts=dict(activity.counts),
            counts_saved=activity.saved,
            material=activity.material,
            delivery=activity.delivery,
            quota=activity.quota if grant and c.idle_allowed else "",
            after_minutes=c.config.get("idle_after_minutes", 10),
            interval=c.config.get("consider_minutes", 20),
            next_minutes=self.link.minutes_to_check,
            last=c.last,
            outcome=c.outcome,
            busy=c.busy_kind,
            owner_bound=c.binding.ready,
            views=[
                {
                    **asdict(v),
                    "streak": self.link.empty_streaks.get(self.link.group_key(v), 0)
                    if v.idle and c.idle_allowed and grant
                    else 0,
                }
                for v in presets.views
            ]
            if presets
            else [],
            revision=presets.revision if presets else "",
        )

    async def api_status(self):
        try:
            self._authorize()
            return json_response(
                await self.status(), headers={"Cache-Control": "no-store"}
            )
        except VisionError as exc:
            return error_response(str(exc), status_code=403)
        except Exception:
            return error_response("无法读取镜头状态。")

    async def control(self):
        try:
            self._authorize()
            raw = await request.body()
            if len(raw) > 2048:
                raise VisionError("请求过长。")
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("guard") != self.guard:
                raise VisionError("页面已失效，请刷新后再操作。")
            action = body.get("action", "")
            target = body.get("target", "")
            name = body.get("name", "")
            revision = body.get("revision", "")
            city = body.get("city")
            idle = body.get("idle", False)
            if (
                not all(isinstance(x, str) for x in (action, target, name, revision))
                or (city is not None and not isinstance(city, str))
                or type(idle) is not bool
            ):
                raise VisionError("操作参数无效。")
            self.ctrl.last_private = monotonic()
            position = None
            if action in ("pause", "resume"):
                self.ctrl.pause(action == "pause")
                self.link.forget()
            elif action in ("idle_off", "idle_on"):
                self.ctrl.switch_idle(action == "idle_on")
                self.link.forget()
            else:
                position = await self.ctrl.manage(
                    action, target, revision=revision, name=name, idle=idle, city=city
                )
                if action in ("save", "edit", "remove"):
                    self.link.forget()
            self.link.ensure_feed()
            response = await self.status()
            if position:
                response["position"] = asdict(position)
            return json_response(response, headers={"Cache-Control": "no-store"})
        except VisionError as exc:
            return error_response(str(exc))
        except Exception:
            return error_response("操作未确认，未自动重试。")
