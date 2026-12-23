"""Local daily totals and bounded CEP receipts. No captions, event times or IDs on disk."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from .device import write_atomic

COUNTERS = (
    "timed_choices",
    "entry_choices",
    "timed_views",
    "entry_views",
    "entries",
    "view_rounds",
    "extra_views",
    "empty_rounds",
    "boosted",
    "stopped",
    "declined",
    "no_topic",
    "topics",
    "deduplicated",
    "submitted",
    "accepted",
    "rejected",
    "unknown",
    "delivered",
    "expired",
    "skipped",
)
REASONS = {
    "daily_budget_exhausted": "今日主动联系额度已满",
    "contact_delivery_budget": "今日主动联系额度已满",
    "unanswered_paused": "连续未回复，主动联系暂停",
    "proactive_denied": "陪伴插件限制主动联系",
    "proactive_quiet_hours": "处于免打扰时段",
    "quiet_hours": "处于免打扰时段",
    "role_sleeping": "角色正在睡眠",
    "foreground_busy": "正在对话",
    "external_activity_busy": "正在进行其他活动",
    "driving_quiet_shield": "驾驶免打扰",
    "proactive_disabled": "主动聊天未开启",
    "contact_automatic_disabled": "自动联系未开启",
    "proactive_paused": "主动联系暂停",
    "duplicate_idempotency_key": "重复素材",
    "capability_denied": "未授权提交素材",
    "account_not_authorized": "当前窗口未授权",
    "schedule_unavailable": "陪伴调度暂不可用",
    "duplicate_or_rejected": "素材重复或未被调度接收",
}


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


class Activity:
    """Count only verified transitions. A queued suggestion is not a delivered message."""

    def __init__(self, folder: Path):
        self.path = folder / "today.json"
        self.date = today()
        self.counts = dict.fromkeys(COUNTERS, 0)
        self.pending = {}
        self.last_offer = ""
        self.quota = ""
        self.saved = True
        self.material = "尚未产生素材"
        self.delivery = "暂无回执"
        try:
            data = json.loads(self.path.read_bytes())
            if isinstance(data, dict) and data.get("date") == self.date:
                for key in COUNTERS:
                    value = data.get(key)
                    if type(value) is int and value >= 0:
                        self.counts[key] = value
        except (OSError, ValueError):
            pass

    def clear(self):
        self.pending.clear()
        self.last_offer = self.quota = ""
        self.material = "尚未产生素材"
        self.delivery = "暂无回执"

    def bump(self, *keys):
        day = today()
        reset = day != self.date
        if reset:
            self.date = day
            self.counts = dict.fromkeys(COUNTERS, 0)
            self.clear()
        for key in keys:
            self.counts[key] += 1
        if keys or reset:
            try:
                write_atomic(
                    self.path, json.dumps({"date": self.date, **self.counts}).encode()
                )
                self.saved = True
            except OSError:
                self.saved = False

    def policy(self, state):
        used, limit = state.get("daily_used"), state.get("daily_limit")
        self.quota = (
            f"{used} / {limit}" if type(used) is int and type(limit) is int else ""
        )

    @staticmethod
    def can_prioritize(state: dict) -> bool:
        """Timely signals must obey the same unanswered pause as ordinary chat."""
        used, limit = state.get("daily_used"), state.get("daily_limit")
        return (
            state.get("share_channel_available") is True
            and state.get("unanswered_paused") is False
            and state.get("foreground_busy") is False
            and state.get("quiet_hours_active") is False
            and state.get("proactive_denied") is False
            and not state.get("proactive_policy_reason")
            and type(used) is int
            and type(limit) is int
            and used >= 0
            and (limit == 0 or used < limit)
        )

    def result(self, doc, version, *, priority=False):
        if not isinstance(doc, dict) or type(doc.get("accepted")) is not bool:
            self.bump("unknown")
            self.material = "未确认收件，未重试"
            return
        if not doc["accepted"]:
            self.bump("rejected")
            reason = str(doc.get("reason") or doc.get("error") or "")
            self.material = "未接收 · " + REASONS.get(reason, "陪伴插件拒收")
            return
        if priority:
            self.bump("accepted", "boosted")
        else:
            self.bump("accepted")
        self.material = ("已优先接收" if priority else "已接收") + "，等待陪伴插件判断"
        self.delivery = "尚未确认发送"
        cid = doc.get("contact_id")
        self.last_offer = cid if isinstance(cid, str) and len(cid) <= 128 else ""
        if self.last_offer:
            self.pending[self.last_offer] = (version, monotonic() + 1200)

    async def refresh(self, api, args):
        """Poll only this binding's short-lived external contact IDs."""
        getter = getattr(api, "get_proactive_contact_status", None)
        for cid, (version, deadline) in tuple(self.pending.items()):
            if args.get("authorization_version") != version or monotonic() >= deadline:
                self.pending.pop(cid, None)
                if cid == self.last_offer:
                    self.delivery = "未取得最终回执"
                continue
            if not callable(getter):
                continue
            try:
                async with asyncio.timeout(3):
                    doc = await getter(contact_id=cid, **args)
            except Exception:
                continue
            if (
                cid not in self.pending
                or not isinstance(doc, dict)
                or doc.get("contact_id") != cid
            ):
                continue
            state = doc.get("status")
            if state == "delivered" and doc.get("delivered") is True:
                result, label = "delivered", "确认送达"
            elif state == "skipped" and doc.get("reason") == "signal_expired":
                result, label = "expired", "素材过期，未确认送达"
            elif state in ("skipped", "failed", "cancelled"):
                result, label = "skipped", "陪伴插件跳过或投递失败"
            else:
                continue
            self.pending.pop(cid, None)
            self.bump(result)
            if cid == self.last_offer:
                self.delivery = label
