"""开发期冒烟测试：不依赖 Class Widgets 主体，直接跑通后端。

.venv/bin/python tools/smoke_test.py
"""

import sys
import types
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 主体会在运行时注入 ClassWidgets.SDK，这里用 pydantic 顶替以便离线测试
if "ClassWidgets.SDK" not in sys.modules:
    from pydantic import BaseModel

    stub = types.ModuleType("ClassWidgets.SDK")
    stub.ConfigBaseModel = BaseModel
    sys.modules["ClassWidgets.SDK"] = stub

from weather import codes
from weather.alerts import build_alert
from weather.cities import CityRepository
from weather.config import WeatherConfig
from weather.models import COORDINATES, DailyEntry, Location, Snapshot
from weather.providers import ProviderError, create, provider_classes
from weather.schedule import ScheduleNoticeTracker
from weather.service import build_payload

PASS, FAIL = "  ok ", "FAIL "
failures = 0


def check(label, condition, detail=""):
    global failures
    if condition:
        print(f"{PASS}{label}{(' — ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"{FAIL}{label}{(' — ' + detail) if detail else ''}")


def section(name):
    print(f"\n=== {name} ===")


section("天气代码与图标")
xiaomi = codes.status_table("xiaomi_weather_status.json")
check("小米 0 -> 晴", xiaomi.describe(0) == "晴", xiaomi.describe(0))
check("小米 0 归一化", xiaomi.canonical(0) == 0)
qweather = codes.status_table("qweather_status.json")
check(
    "和风 305 归一化为小雨",
    qweather.canonical(305) == 7,
    f"canonical={qweather.canonical(305)}",
)
meteo = codes.status_table("open_meteo_status.json")
check(
    "Open-Meteo 95 归一化为雷阵雨",
    meteo.canonical(95) == 4,
    f"canonical={meteo.canonical(95)}",
)
amap = codes.status_table("amap_weather_status.json")
check(
    "高德「中雨」反查",
    amap.canonical_from_text("中雨") == 8,
    f"canonical={amap.canonical_from_text('中雨')}",
)
check(
    "高德「雷阵雨」优先于「阵雨」",
    amap.canonical_from_text("雷阵雨") == 4,
    f"canonical={amap.canonical_from_text('雷阵雨')}",
)

check("晴天白天图标", codes.icon_slug(0, False) == "clear-day")
check("晴天夜间图标", codes.icon_slug(0, True) == "clear-night")
missing = [
    canonical
    for canonical in list(range(36)) + [53, 99]
    for night in (False, True)
    if not codes.icon_file(codes.icon_slug(canonical, night)).exists()
]
check("所有归一化编号都有图标文件", not missing, f"缺失 {missing}")
check(
    "图标路径是 file:// URI（qt-lottie 只认 isLocalFile）",
    codes.icon_path("clear-day").startswith("file:///"),
    codes.icon_path("clear-day"),
)
for severity, slug in codes.SEVERITY_ICON.items():
    check(f"预警图标 {severity}", codes.icon_file(slug).name == f"{slug}.json")
check("降水判定", codes.is_precipitation(8) and not codes.is_precipitation(0))


section("预警解析")
cases = [
    (
        "市气象台发布高温红色预警[Ⅰ级/特别重大]",
        "red",
        "预计未来1小时内，最高气温将升至40℃以上。",
        "高温红色预警",
        ["1", "≥40"],
    ),
    (
        "海南省海口市气象台发布暴雨橙色预警[Ⅲ级/较重]",
        "orange",
        "预计未来3小时内降雨量将达50毫米以上。",
        "暴雨橙色预警",
        ["3", "≥50"],
    ),
    (
        "台风蓝色预警",
        "blue",
        "预计未来24小时内，平均风力可达7级以上。",
        "台风蓝色预警",
        ["24", "≥7"],
    ),
    (
        "暴雪黄色预警信号",
        "yellow",
        "预计未来12小时内降雪量将达6毫米。",
        "暴雪黄色预警",
        ["12", "6"],
    ),
]
for raw_title, severity_value, text, expected_title, expected_values in cases:
    alert = build_alert(raw_title, severity_value, text)
    values = [item["value"] for item in alert["metrics"]]
    check(f"标题 {expected_title}", alert["title"] == expected_title, alert["title"])
    check(f"指标 {expected_values}", values == expected_values, str(alert["metrics"]))

no_metrics = build_alert("高温预警", "红色", "天气炎热，请注意防暑。")
check("无法解析指标时留空", no_metrics["metrics"] == [], str(no_metrics["metrics"]))


section("城市库")
for database, sample in (("xiaomi_weather.db", "海口"), ("amap_weather.db", "海口")):
    repository = CityRepository(database)
    provinces = repository.provinces()
    check(f"{database} 省份数量", len(provinces) == 34, str(len(provinces)))
    first = repository.cities(0)
    check(
        f"{database} 首个省份有城市",
        len(first) > 0,
        f"{len(first)} 个，例如 {first[:1]}",
    )
    found = repository.search(sample)
    check(f"{database} 搜索「{sample}」", len(found) > 0, str(found[:2]))
    if found:
        name = repository.name_for_code(found[0]["code"])
        check(f"{database} 代码反查", bool(name), name)


section("到点提醒文案")
for canonical, label, expected in (
    (0, "晴", "阳光明媚，宜出门走走。"),
    (1, "多云", "云影徘徊，出门无妨。"),
    (2, "阴", "云层低垂，天光柔和。"),
    (3, "阵雨", "阵雨忽至，伞在身边。"),
    (4, "雷阵雨", "雷声隐隐，雨势渐近。"),
    (5, "冰雹", "冰雹骤落，户外不宜。"),
    (6, "雨夹雪", "雨雪相杂，伞衣宜备。"),
    (7, "小雨", "细雨如丝，雨具宜备。"),
    (8, "中雨", "雨势渐密，路面湿滑。"),
    (9, "大雨", "大雨滂沱，出行困难。"),
    (14, "小雪", "雪花纷飞，气温偏低。"),
    (17, "暴雪", "风雪交加，天地苍茫。"),
    (18, "雾", "雾气氤氲，景物朦胧。"),
    (19, "冻雨", "冻雨路滑，行走不易。"),
    (20, "沙尘暴", "沙尘漫卷，空气浑浊。"),
    (32, "大风", "风势正紧，帽子易飞。"),
    (53, "霾", "霾色沉沉，空气浑浊。"),
):
    pool = codes.outdoor_sentences(canonical)
    check(f"室外文案 {label}", pool[0] == expected, pool[0])
    check(
        f"室外文案池 {label}",
        len(pool) == 10 and len(set(pool)) == 10 and all(pool),
        f"{len(pool)} 条，{len(set(pool))} 种",
    )
check("未知编号不提醒", codes.outdoor_sentences(codes.UNKNOWN) == ())

night_pool = codes.outdoor_sentences(0, night=True)
check("夜间晴天文案", night_pool[0] == "夜空清朗，晚风微凉。", night_pool[0])
check(
    "夜间文案池",
    len(night_pool) == 10 and len(set(night_pool)) == 10 and all(night_pool),
    f"{len(night_pool)} 条，{len(set(night_pool))} 种",
)
check(
    "夜间晴天文案不与白天重复",
    set(night_pool).isdisjoint(codes.outdoor_sentences(0)),
)
check(
    "夜间多云 / 阴也有独立文案",
    codes.outdoor_sentences(1, night=True) != codes.outdoor_sentences(1)
    and codes.outdoor_sentences(2, night=True) != codes.outdoor_sentences(2),
)
check(
    "雨天夜间沿用天气文案",
    codes.outdoor_sentences(7, night=True) == codes.outdoor_sentences(7),
)

notice_snapshot = Snapshot(
    canonical=3,
    description="阵雨",
    temperature=18,
    temp_high=25,
    temp_low=18,
    city="海口",
)
notice_snapshot.tomorrow = DailyEntry(
    canonical=7, description="小雨", temp_high=20, temp_low=16
)
notice_payload = build_payload(notice_snapshot, Location(name="海口"), None)
check(
    "室外提醒文案池进 payload",
    notice_payload["outdoorTexts"] == list(codes.outdoor_sentences(3)),
    f"{len(notice_payload['outdoorTexts'])} 条",
)
night_snapshot = Snapshot(canonical=0, night=True, description="晴", temperature=8)
night_payload = build_payload(night_snapshot, Location(name="测试"), None)
check(
    "夜间 payload 使用夜版文案",
    night_payload["outdoorTexts"] == list(codes.outdoor_sentences(0, night=True)),
    night_payload["outdoorTexts"][0],
)
tomorrow = notice_payload["tomorrow"]
check("明日提醒可用", tomorrow["available"] is True)
check(
    "明日提醒文案池是否 10 条",
    len(tomorrow["texts"]) == 10 and len(set(tomorrow["texts"])) == 10,
    f"{len(tomorrow['texts'])} 条",
)
check(
    "明日提醒首条是单行文案",
    tomorrow["texts"][0] == "明日细雨将至，雨具宜备。",
    tomorrow["texts"][0],
)
check("明日提醒带具体描述", tomorrow.get("description") == "小雨", tomorrow.get("description"))
check(
    "明日提醒带温度区间",
    (tomorrow.get("temperatureLow"), tomorrow.get("temperatureHigh")) == ("16", "20"),
    f"{tomorrow.get('temperatureLow')}~{tomorrow.get('temperatureHigh')}",
)
check(
    "明日提醒带图标",
    tomorrow["iconPath"].endswith("drizzle.json"),
    tomorrow["iconPath"].rsplit("/", 1)[-1],
)
plain_tomorrow = Snapshot(canonical=0)
plain_tomorrow.tomorrow = DailyEntry(canonical=0, temp_high=26, temp_low=18)
plain_payload = build_payload(plain_tomorrow, Location(name="测试"), None)
check(
    "明日描述回落到统一中文名",
    plain_payload["tomorrow"].get("description") == "晴",
    plain_payload["tomorrow"].get("description"),
)
no_tomorrow = build_payload(Snapshot(), Location(), None)
check("没有明日数据时不提醒", no_tomorrow["tomorrow"]["available"] is False)


def tomorrow_texts(
    canonical: int, tomorrow_high: float, today_high: float = 25
) -> list[str]:
    """构造一次明日提醒，返回文案池。"""
    snapshot = Snapshot(canonical=0, temp_high=today_high)
    snapshot.tomorrow = DailyEntry(canonical=canonical, temp_high=tomorrow_high)
    payload = build_payload(snapshot, Location(name="测试"), None)
    return list(payload["tomorrow"].get("texts", []))


for canonical, tomorrow_high, expected, label in (
    (7, 18, "明日风雨添凉，伞与外套宜备。", "大幅降温 + 雨"),
    (14, 18, "明日风雪骤寒，厚衣正当其时。", "大幅降温 + 雪"),
    (7, 32, "明日雨暖交加，雨具宜备，衣着宜轻。", "大幅升温 + 雨"),
    (0, 18, "明日气温骤降，不加衣服冻死你喵。", "大幅降温"),
    (0, 32, "明日暖意回升，衣可稍减。", "大幅升温"),
    (7, 22, "明日细雨将至，雨具宜备。", "有雨"),
    (14, 22, "明日有雪，气温偏低。", "有雪"),
    (6, 22, "明日雨雪交加，厚衣雨具皆宜。", "雨夹雪"),
    (0, 21, "明日微凉，衣可加一件。", "普通降温"),
    (0, 29, "明日稍暖，衣可略减。", "普通升温"),
    (0, 25, "明日晴光可期，宜出门走走。", "晴"),
    (1, 25, "明日云影轻移，天气尚可。", "多云"),
    (2, 25, "明日天色微沉，气温尚稳。", "阴"),
    (18, 25, "明日晨雾未散，行路宜缓。", "雾"),
    (53, 25, "明日霾色未清，空气污浊。", "霾"),
    (20, 25, "明日风沙将起，空气干燥。", "沙尘"),
    (32, 25, "明日风大，行路费力。", "大风"),
):
    pool = tomorrow_texts(canonical, tomorrow_high)
    first = pool[0] if pool else ""
    check(f"明日文案 {label}", first == expected, first)
    check(
        f"明日文案池 {label}",
        len(pool) == 10 and len(set(pool)) == 10 and all(pool),
        f"{len(pool)} 条，{len(set(pool))} 种",
    )
check("明日未知天气不提醒", tomorrow_texts(codes.UNKNOWN, 25) == [])


section("课间 / 放学提醒判定")


def entry(kind, start, end, ident="e"):
    return {"id": ident, "type": kind, "startTime": start, "endTime": end}


def at(hour, minute, second=0):
    return datetime(2026, 12, 5, hour, minute, second)


tracker = ScheduleNoticeTracker()
class_1 = entry("class", "10:00", "10:45", "c1")
class_2 = entry("class", "11:00", "11:45", "c2")
check("首次观察不触发", tracker.update(class_1, [], at(10, 0)) is None)
event = tracker.update(None, [class_2], at(10, 45))
check(
    "课间时长按下一节课开始计算",
    event is not None and event.kind == "break" and event.minutes == 15,
    str(event),
)
check("课间结束后不重复触发", tracker.update(None, [class_2], at(10, 46)) is None)
check("进入下一节课不触发", tracker.update(class_2, [], at(11, 0)) is None)
event = tracker.update(None, [], at(11, 45))
check(
    "最后一节课触发放学",
    event is not None and event.kind == "dismissal",
    str(event),
)

tracker = ScheduleNoticeTracker()
tracker.update(entry("class", "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(entry("activity", "11:00", "12:00", "a1"), [], at(10, 45))
check(
    "最后一节后接活动仍算放学",
    event is not None and event.kind == "dismissal",
    str(event),
)

tracker = ScheduleNoticeTracker()
tracker.update(entry("class", "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(
    entry("activity", "11:00", "12:00", "a1"),
    [entry("class", "13:00", "13:45", "c3")],
    at(10, 45),
)
check("课后活动期间不按课间提醒", event is None, str(event))

tracker = ScheduleNoticeTracker()
tracker.update(entry("class", "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(entry("break", "10:45", "11:00", "b1"), [class_2], at(10, 45))
check(
    "显式 break 条目也按到下一节课计算",
    event is not None and event.kind == "break" and event.minutes == 15,
    str(event),
)

tracker = ScheduleNoticeTracker()
tracker.update(entry("class", "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(None, [entry("class", "10:45", "11:30", "c2")], at(10, 45))
check("连续上课不触发", event is None, str(event))

tracker = ScheduleNoticeTracker()
tracker.update(entry("class", "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(None, [class_2], at(10, 30))
check("课中编辑课表不误判为下课", event is None, str(event))

tracker = ScheduleNoticeTracker()
tracker.update(entry("activity", "10:00", "10:45", "a1"), [], at(10, 0))
event = tracker.update(None, [class_2], at(10, 45))
check("活动结束不触发下课", event is None, str(event))


class _EnumValue:
    """模拟 pydantic 的 EntryType：str 子类，取 .value 才是小写值。"""

    def __init__(self, value):
        self.value = value


tracker = ScheduleNoticeTracker()
tracker.update(entry(_EnumValue("class"), "10:00", "10:45", "c1"), [], at(10, 0))
event = tracker.update(None, [class_2], at(10, 45))
check(
    "兼容 EntryType 枚举",
    event is not None and event.kind == "break" and event.minutes == 15,
    str(event),
)


section("提供商注册")
ids = [cls.id for cls in provider_classes()]
check("五个数据源", len(ids) == 5, str(ids))
for provider_class in provider_classes():
    if provider_class.database:
        check(
            f"{provider_class.id} 城市库存在",
            (ROOT / "data" / provider_class.database).exists(),
        )


section("在线抓取（需要网络）")


def try_fetch(provider_id, location, label):
    provider = create(provider_id)
    if provider is None:
        check(label, False, "未注册")
        return None
    try:
        snapshot = provider.fetch(location)
    except ProviderError as error:
        print(f"{FAIL}{label} — {error}")
        return None
    payload = build_payload(snapshot, location, provider)
    check(
        label,
        payload["available"] and payload["temperature"] != "",
        f"{payload.get('description', '')} {payload.get('temperature')}° "
        f"icon={payload['iconPath'].rsplit('/', 1)[-1]} "
        f"hourly={len(payload['hourly'])} "
        f"alert={payload['alert'].get('active')} precip={payload['precipitation'].get('active')}",
    )
    return payload


try_fetch(
    "open_meteo",
    Location(mode=COORDINATES, latitude=20.03, longitude=110.32, name="海口"),
    "Open-Meteo 海口",
)
try_fetch(
    "xiaomi_weather",
    Location(code="101310101", name="海口", latitude=20.03, longitude=110.32),
    "小米天气 海口",
)

meteo_provider = create("open_meteo")
results = meteo_provider.search_cities("柏林")
check("Open-Meteo 城市搜索「柏林」", len(results) > 0, str(results[:2]))


section("不可用状态")
fallback = build_payload(None, Location(), None, "未选择城市")
check("不可用有黄色图标", fallback["iconPath"].endswith("code-yellow.json"))
check("不可用带错误文案", fallback["error"] == "未选择城市")
check(
    "不可用时无预警/降水",
    not fallback["alert"]["active"] and not fallback["precipitation"]["active"],
)


section("配置默认值")
config = WeatherConfig()
check("默认数据源", config.provider == "xiaomi_weather")
check("默认刷新间隔", config.refresh_minutes == 5)
check("api_keys 独立", WeatherConfig().api_keys is not config.api_keys)

print(f"\n{'全部通过' if not failures else str(failures) + ' 项失败'}")
sys.exit(1 if failures else 0)
