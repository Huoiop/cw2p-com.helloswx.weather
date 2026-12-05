"""把 CW2 课表运行时的 entry 变化翻译成「课间 / 放学」提醒事件。

CW2 的 ``PluginAPI.runtime`` 每秒刷新一次 ``current_entry`` / ``next_entries``；
本模块只做纯数据判断，不依赖 Qt 或 CW2 本体，方便在 smoke test 里覆盖：

- 一节课结束时，若当天还有后续课程：产生 ``break`` 事件，时长 = 下一节课开始 -
  本节课结束（显式 break 条目也按这个口径算，更接近「课间到下一节上课」）。
- 一节课结束时，若当天已经没有后续课程：产生 ``dismissal`` 事件（最后一节课，
  交给明日天气提醒）。
- 连续两节课（中间没有空档）或课后紧接 activity 且后面还有课：不产生事件。

规则全部以「上一秒还在上 class」为前提；activity 结束不算下课。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class ScheduleEvent:
    """一次需要通知界面的课表事件。"""

    #: ``break``（课间）或 ``dismissal``（最后一节课）
    kind: str
    #: 事件唯一键（日期 + 上节课 id / 起止时间），用于界面去重
    key: str
    #: 课间分钟数；``dismissal`` 为 0
    minutes: int = 0


def _as_mapping(entry: Any) -> Mapping[str, Any] | None:
    if entry is None:
        return None
    if isinstance(entry, Mapping):
        return entry
    dump = getattr(entry, "model_dump", None)
    if callable(dump):
        result = dump()
        if isinstance(result, Mapping):
            return result
    return None


def _type_of(entry: Mapping[str, Any] | None) -> str:
    if not entry:
        return ""
    value = entry.get("type", "")
    # pydantic 的 EntryType 是 str 子类，但 str(Enum) 可能返回 "EntryType.CLASS"，
    # 所以优先取 .value。
    value = getattr(value, "value", value)
    return str(value).strip().lower()


def _clock_minutes(value: Any) -> int | None:
    """把 ``HH:MM`` 转成当天分钟数；格式不对返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if ":" not in text or len(text) > 5:
        return None
    hour_text, minute_text = text.split(":", 1)
    if not (1 <= len(hour_text) <= 2) or len(minute_text) != 2:
        return None
    if not hour_text.isdigit() or not minute_text.isdigit():
        return None
    hour, minute = int(hour_text), int(minute_text)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _now_minutes(now: datetime | None) -> float | None:
    if now is None:
        return None
    return (
        now.hour * 60
        + now.minute
        + now.second / 60
        + now.microsecond / 60_000_000
    )


def _event_key(now: datetime | None, entry: Mapping[str, Any]) -> str:
    day = now.strftime("%Y-%m-%d") if isinstance(now, datetime) else ""
    return "|".join(
        (
            day,
            str(entry.get("id", "")),
            str(entry.get("startTime", "")),
            str(entry.get("endTime", "")),
        )
    )


class ScheduleNoticeTracker:
    """按秒喂入运行时状态，在课堂结束的那一拍返回事件。

    调用方只需要每次 ``runtime.updated`` 时调用 :meth:`update`；第一次调用
    （以及插件中途启动）只记录状态，不会补发提醒。
    """

    def __init__(self) -> None:
        self._previous: Mapping[str, Any] | None = None

    def reset(self) -> None:
        """丢弃上一份状态（插件卸载 / 切换课表后调用）。"""
        self._previous = None

    def update(
        self,
        entry: Mapping[str, Any] | Any | None,
        next_entries: list[Mapping[str, Any] | Any] | None,
        now: datetime | None = None,
    ) -> ScheduleEvent | None:
        current = _as_mapping(entry)
        previous, self._previous = self._previous, current

        if previous is None or _type_of(previous) != "class":
            return None
        if _type_of(current) == "class":
            # 连续上课，中间没有课间。
            return None

        # 只在真正临近下课时判断：用户在课中编辑课表也会让 current_entry 消失，
        # 系统睡眠 / 长时间卡顿后恢复也不该补发一个早已过去的「下课」。
        end_minutes = _clock_minutes(previous.get("endTime"))
        now_minutes = _now_minutes(now)
        if end_minutes is not None and now_minutes is not None:
            if now_minutes < end_minutes or now_minutes > end_minutes + 2:
                return None

        upcoming = [_as_mapping(item) for item in (next_entries or [])]
        upcoming_classes = [
            item for item in upcoming if item and _type_of(item) == "class"
        ]
        key = _event_key(now, previous)

        if not upcoming_classes:
            # 当天最后一节课：后面有 activity 也算（活动结束后不会再「下课」）。
            return ScheduleEvent("dismissal", key)

        if _type_of(current) == "activity":
            # 课后活动期间不是课间；活动结束也不按 class 下课处理。
            return None

        starts = [
            start
            for item in upcoming_classes
            if (start := _clock_minutes(item.get("startTime"))) is not None
        ]
        if not starts or end_minutes is None:
            return None
        minutes = min(starts) - end_minutes
        if minutes <= 0:
            return None
        return ScheduleEvent("break", key, minutes)


__all__ = ["ScheduleEvent", "ScheduleNoticeTracker"]
