"""天气代码归一化与 Meteocons 图标映射。

各家 API 的天气代码互不相同，这里统一折算成 ``data/xiaomi_weather_status.json``
使用的编号（0 晴 / 1 多云 / 2 阴 / …），再由归一化编号映射到 Meteocons 图标。
"""

import json
from functools import lru_cache
from pathlib import Path

from . import DATA_DIR, LOTTIE_DIR

UNKNOWN = 99

# 归一化编号 -> (白天图标, 夜间图标)
_METEOCONS: dict[int, tuple[str, str]] = {
    0: ("clear-day", "clear-night"),
    1: ("partly-cloudy-day", "partly-cloudy-night"),
    2: ("overcast-day", "overcast-night"),
    3: ("partly-cloudy-day-rain", "partly-cloudy-night-rain"),
    4: ("thunderstorms-day-rain", "thunderstorms-night-rain"),
    5: ("hail", "hail"),
    6: ("sleet", "sleet"),
    7: ("drizzle", "drizzle"),
    8: ("rain", "rain"),
    9: ("rain", "rain"),
    10: ("extreme-rain", "extreme-rain"),
    11: ("extreme-rain", "extreme-rain"),
    12: ("extreme-rain", "extreme-rain"),
    13: ("partly-cloudy-day-snow", "partly-cloudy-night-snow"),
    14: ("snow", "snow"),
    15: ("snow", "snow"),
    16: ("snow", "snow"),
    17: ("extreme-snow", "extreme-snow"),
    18: ("fog-day", "fog-night"),
    19: ("sleet", "sleet"),
    20: ("dust-day", "dust-night"),
    21: ("rain", "rain"),
    22: ("rain", "rain"),
    23: ("extreme-rain", "extreme-rain"),
    24: ("extreme-rain", "extreme-rain"),
    25: ("extreme-rain", "extreme-rain"),
    26: ("snow", "snow"),
    27: ("snow", "snow"),
    28: ("extreme-snow", "extreme-snow"),
    29: ("dust", "dust"),
    30: ("dust-day", "dust-night"),
    31: ("dust", "dust"),
    32: ("wind", "wind"),
    33: ("tornado", "tornado"),
    34: ("snow", "snow"),
    35: ("mist", "mist"),
    53: ("haze", "haze"),
    UNKNOWN: ("not-available", "not-available"),
}

# 含降水的归一化编号
_PRECIPITATION = frozenset(
    {
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
        17,
        19,
        21,
        22,
        23,
        24,
        25,
        26,
        27,
        28,
        34,
    }
)

# 光晕颜色取自设计稿（node 25:579 / 427:240）
GLOW_DAY = ("#F8AF18", 0.15)
GLOW_NIGHT = ("#72B9D5", 0.30)
GLOW_RAIN = ("#0A5AD4", 0.15)
GLOW_UNAVAILABLE = ("#FDE047", 0.15)

SEVERITY_GLOW: dict[str, tuple[str, float]] = {
    "blue": ("#0A5AD4", 0.15),
    "yellow": ("#FDE047", 0.15),
    "orange": ("#FB923C", 0.15),
    "red": ("#EF4444", 0.15),
}

SEVERITY_ICON: dict[str, str] = {
    "blue": "code-blue",
    "yellow": "code-yellow",
    "orange": "code-orange",
    "red": "code-red",
}


class StatusTable:
    """单个提供商的天气代码对照表。"""

    def __init__(self, filename: str):
        self._to_canonical: dict[str, int] = {}
        self._describe: dict[str, str] = {}
        self._text_to_canonical: dict[str, int] = {}

        path = DATA_DIR / filename
        try:
            entries: list[dict] = json.loads(path.read_text(encoding="utf-8"))[
                "weatherinfo"
            ]
        except (OSError, ValueError, KeyError):
            entries = []

        for entry in entries:
            raw = str(entry.get("code"))
            text = str(entry.get("wea", ""))
            canonical = int(entry.get("original_code", entry.get("code", UNKNOWN)))
            self._to_canonical[raw] = canonical
            self._describe[raw] = text
            # 同一描述可能对应多个原始代码，保留第一个即可
            self._text_to_canonical.setdefault(text, canonical)

    def canonical(self, code: object) -> int:
        return self._to_canonical.get(str(code), UNKNOWN)

    def describe(self, code: object) -> str:
        return self._describe.get(str(code), "")

    def canonical_from_text(self, text: str) -> int:
        """按天气描述反查，用于只返回中文描述的高德 / 腾讯。"""
        if not text:
            return UNKNOWN
        if text in self._text_to_canonical:
            return self._text_to_canonical[text]
        # 退化为包含匹配，优先匹配更长的描述（"雷阵雨" 先于 "阵雨"）
        best: str | None = None
        for candidate in self._text_to_canonical:
            if not candidate or candidate not in text:
                continue
            if best is None or len(candidate) > len(best):
                best = candidate
        return self._text_to_canonical[best] if best else UNKNOWN


@lru_cache(maxsize=8)
def status_table(filename: str) -> StatusTable:
    return StatusTable(filename)


def icon_slug(canonical: int, night: bool = False) -> str:
    day_slug, night_slug = _METEOCONS.get(canonical, _METEOCONS[UNKNOWN])
    return night_slug if night else day_slug


def canonical_description(canonical: int) -> str:
    """归一化编号对应的中文天气描述。

    Open-Meteo 等数据源只给英文描述，统一回落到这里保证界面语言一致。
    """
    return status_table("xiaomi_weather_status.json").describe(canonical)


def icon_file(slug: str) -> Path:
    """图标文件路径；缺失时回退到 ``not-available``。"""
    path = LOTTIE_DIR / f"{slug}.json"
    if not path.exists():
        path = LOTTIE_DIR / "not-available.json"
    return path


def icon_path(slug: str) -> str:
    """给 QML 用的 ``file://`` URI。

    qt-lottie 只在 ``QUrl.isLocalFile()`` 为真时加载文件，
    而 QML 把裸路径字符串转成 QUrl 时不会带 file 协议，因此这里必须返回 URI。
    """
    return icon_file(slug).resolve().as_uri()


@lru_cache(maxsize=1)
def _icon_metrics() -> dict[str, float]:
    """各图标内容在画布中的占比，由 ``tools/build_icon_metrics.py`` 生成。"""
    try:
        return json.loads((LOTTIE_DIR / "metrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def icon_scale(slug: str) -> float:
    """渲染框相对设计尺寸的放大倍数。

    Meteocons 在 128×128 画布里留白很多且各图标不一致，按设计稿的尺寸
    直接渲染会偏小。把渲染框放大 1/占比，图标内容才等于设计稿尺寸。
    """
    ratio = _icon_metrics().get(slug, 0.0)
    if ratio <= 0:
        return 1.0
    return round(1.0 / ratio, 4)


def icon_visual(slug: str) -> dict[str, object]:
    """QML 需要的一组图标信息：路径 + 放大倍数。"""
    return {"iconPath": icon_path(slug), "iconScale": icon_scale(slug)}


def is_precipitation(canonical: int) -> bool:
    return canonical in _PRECIPITATION


#: 纯降雪编号（雨夹雪 6 单独处理）
_SNOW = frozenset({13, 14, 15, 16, 17, 26, 27, 28, 34})
#: 雨夹雪
_MIXED_PRECIPITATION = frozenset({6})
#: 雾 / 霾 / 沙尘
_FOG = frozenset({18, 35})
_HAZE = frozenset({53})
_DUST = frozenset({20, 29, 30, 31})


def is_snow(canonical: int) -> bool:
    return canonical in _SNOW


def is_mixed_precipitation(canonical: int) -> bool:
    return canonical in _MIXED_PRECIPITATION


def is_fog(canonical: int) -> bool:
    return canonical in _FOG


def is_haze(canonical: int) -> bool:
    return canonical in _HAZE


def is_dust(canonical: int) -> bool:
    return canonical in _DUST


#: 室外提醒每种情境各 10 条，同组编号共用一组文案。
#: 触发提醒时由 QML 随机挑一条，避免天气稳定时反复看到同一句。
#: 文案会显示在教室大屏上：描述天气为主，建议只作「宜 / 可」的轻声提示，不用祈使句。
_OUTDOOR_CLEAR = (
    "阳光明媚，宜出门走走。",
    "天光正好，宜趁此良辰。",
    "晴空万里，出行正当时。",
    "风和日暖，宜缓步慢行。",
    "日色温柔，宜出门散心。",
    "晴光满路，步履也轻快。",
    "天朗气清，正宜活动。",
    "日光融融，宜出门舒展。",
    "碧空如洗，随处皆好景。",
    "暖阳当空，出门正合意。",
)
_OUTDOOR_PARTLY_CLOUDY = (
    "云影徘徊，出门无妨。",
    "半晴半云，出行皆宜。",
    "云絮轻飘，步履从容。",
    "天有薄云，不碍出行。",
    "晴云相间，风光正好。",
    "云开云合，出门亦佳。",
    "云淡风轻，宜自在走走。",
    "云影掠过，天气温和。",
    "疏云蔽日，行路舒爽。",
    "云来云往，出行并无妨碍。",
)
_OUTDOOR_OVERCAST = (
    "云层低垂，天光柔和。",
    "天色沉静，步履从容。",
    "阴云四合，出行无碍。",
    "天光微暗，外衣可添。",
    "云幕低垂，雨意未至。",
    "阴天无雨，宜缓步慢行。",
    "天色略沉，心宽便是晴。",
    "厚云压城，天光黯淡。",
    "阴而不雨，出门无妨。",
    "云色沉沉，心绪仍可平和。",
)
_OUTDOOR_SHOWERS = (
    "阵雨忽至，伞在身边。",
    "云中落雨，来去匆匆。",
    "阵雨无常，伞可随身。",
    "时停时下，雨具宜备。",
    "阵雨频至，路面易湿。",
    "雨点骤落，檐下可歇。",
    "云聚成雨，去留难料。",
    "一阵急雨，转眼即歇。",
    "阵雨将至，雨具随身。",
    "阵雨来急，雨势不长。",
)
_OUTDOOR_THUNDER = (
    "雷声隐隐，雨势渐近。",
    "雷雨将至，天色转暗。",
    "电闪雷鸣，雷雨正酣。",
    "雷声隆隆，雨意渐浓。",
    "雨随雷至，屋檐可避。",
    "雷鸣云暗，不宜外出。",
    "雷雨骤来，声势正盛。",
    "天色骤变，风雨将至。",
    "雷动风起，风雨交加。",
    "雷雨正急，暂未停歇。",
)
_OUTDOOR_HAIL = (
    "冰雹骤落，户外不宜。",
    "冰粒砸落，噼啪有声。",
    "冰雹来急，户外危险。",
    "雹落如豆，密度渐大。",
    "冰雹骤至，路面湿滑。",
    "天降冰粒，出行不利。",
    "冰雹正紧，户外难行。",
    "雹雨突袭，檐下可避。",
    "冰雹密集，外出危险。",
    "冰雹将歇，雨势渐缓。",
)
_OUTDOOR_MIXED = (
    "雨雪相杂，伞衣宜备。",
    "雨点带雪，湿冷明显。",
    "雨雪交至，路面湿滑。",
    "湿冷袭人，寒气渐重。",
    "雨里飞雪，路面易滑。",
    "雨雪混落，寒意明显。",
    "天落雨雪，气温偏低。",
    "雪杂雨丝，地面湿滑。",
    "雨雪纷纭，出行不便。",
    "冷雨夹雪，体感湿冷。",
)
_OUTDOOR_DRIZZLE = (
    "细雨如丝，雨具宜备。",
    "小雨轻诉，伞可随身。",
    "雨丝渐密，路面渐湿。",
    "细雨无声，空气潮湿。",
    "小雨蒙蒙，路面湿滑。",
    "烟雨微凉，外衣可添。",
    "细雨飘忽，时有时无。",
    "雨脚轻落，行路从容。",
    "小雨绵绵，雨具随身。",
    "细雨沾衣，慢行为宜。",
)
_OUTDOOR_MODERATE_RAIN = (
    "雨势渐密，路面湿滑。",
    "中雨正落，雨声渐密。",
    "雨点成线，路面易滑。",
    "雨声渐响，雨具宜备。",
    "雨中行路，积水渐多。",
    "雨幕渐浓，出行不便。",
    "中雨绵绵，空气潮湿。",
    "雨势不小，路面湿滑。",
    "雨脚渐急，户外湿冷。",
    "雨意正浓，雨具宜备。",
)
_OUTDOOR_HEAVY_RAIN = (
    "大雨滂沱，出行困难。",
    "雨势如注，户外难行。",
    "暴雨倾城，低洼易涝。",
    "大雨倾盆，雨势猛烈。",
    "雨幕沉沉，风雨交加。",
    "大雨如泼，路面湿滑。",
    "雨声如鼓，雨势正盛。",
    "暴雨来袭，积水易生。",
    "大雨正急，出行不便。",
    "雨势滂沱，雨幕茫茫。",
)
_OUTDOOR_BLIZZARD = (
    "风雪交加，天地苍茫。",
    "狂风裹雪，户外严寒。",
    "雪势正猛，行路危险。",
    "风雪蔽目，能见度低。",
    "大雪漫天，气温严寒。",
    "风雪正急，出行困难。",
    "雪深路滑，行走不易。",
    "暴雪封路，交通受阻。",
    "寒风卷雪，体感严寒。",
    "雪大风急，户外危险。",
)
_OUTDOOR_SNOW = (
    "雪花纷飞，气温偏低。",
    "雪落无声，寒意渐浓。",
    "细雪飘飘，地面易滑。",
    "落雪天寒，气温低迷。",
    "雪色满城，路面湿滑。",
    "雪意微凉，空气清冷。",
    "雪花簌簌，寒意袭人。",
    "雪光映白，路面积雪。",
    "天降瑞雪，宜添厚衣。",
    "雪意正浓，寒意深重。",
)
_OUTDOOR_FOG = (
    "雾气氤氲，景物朦胧。",
    "大雾弥漫，视野不佳。",
    "雾色蒙蒙，街巷迷蒙。",
    "雾锁街巷，视物不清。",
    "白雾茫茫，远近难辨。",
    "雾气沉沉，视野受阻。",
    "雾中行路，方向难辨。",
    "浓雾未散，能见度低。",
    "雾霭沉沉，视野受限。",
    "雾里看路，前路不明。",
)
_OUTDOOR_FREEZING_RAIN = (
    "冻雨路滑，行走不易。",
    "地面结冰，路面打滑。",
    "冻雨成霜，地面湿滑。",
    "雨落成冰，路面坚硬。",
    "路面湿滑，行走困难。",
    "冻雨微寒，体感湿冷。",
    "冰壳覆路，地面光滑。",
    "冻雨袭城，路面结冰。",
    "脚下易滑，行路艰难。",
    "天降冻雨，出行不便。",
)
_OUTDOOR_DUST = (
    "沙尘漫卷，空气浑浊。",
    "风沙弥漫，能见度低。",
    "黄沙扑面，沙尘正盛。",
    "沙尘正起，天色昏黄。",
    "尘沙迷眼，视野受阻。",
    "风沙漫天，尘雾弥漫。",
    "沙尘滚滚，风势渐强。",
    "土黄漫天，天色昏暗。",
    "沙暴将至，风声转急。",
    "黄沙漫漫，空气干燥。",
)
_OUTDOOR_WIND = (
    "风势正紧，帽子易飞。",
    "大风起兮，行路吃力。",
    "风吹衣袂，风声猎猎。",
    "风劲枝摇，坠物易落。",
    "风大势急，体感偏冷。",
    "狂风阵阵，行路不稳。",
    "风大物飞，树枝易折。",
    "风势不小，衣角翻飞。",
    "迎风而行，寒意扑面。",
    "大风过境，风声不息。",
)
_OUTDOOR_TORNADO = (
    "风势极盛，户外危险。",
    "龙卷风至，风声如吼。",
    "狂风肆虐，行路危险。",
    "风如怒号，危墙易倒。",
    "强风过境，户外难行。",
    "风卷残云，风力极强。",
    "风暴正急，广告牌易坠。",
    "狂风卷地，沙石飞扬。",
    "风大难行，出行危险。",
    "风力惊人，天空阴沉。",
)
_OUTDOOR_HAZE = (
    "霾色沉沉，空气浑浊。",
    "雾霾未散，能见度低。",
    "天色灰蒙，空气欠佳。",
    "空气浑浊，视野朦胧。",
    "霾锁城郭，天色昏暗。",
    "灰霾弥漫，空气污浊。",
    "空气不佳，天色灰暗。",
    "霾气凝重，空气沉闷。",
    "天地灰蒙，室内为宜。",
    "雾霾压城，天色昏黄。",
)

#: 晴 / 多云 / 阴的文案带日光意象，夜间改用下面三组；其余天气与昼夜无关。
_OUTDOOR_CLEAR_NIGHT = (
    "夜空清朗，晚风微凉。",
    "星月分明，夜色温和。",
    "天幕澄净，夜色空明。",
    "夜色清亮，行路安稳。",
    "月朗星稀，夜色宁静。",
    "夜空无云，晚风正好。",
    "星光明净，夜路从容。",
    "夜色如洗，气温微凉。",
    "天开云散，夜间微凉。",
    "清夜无尘，归途平安。",
)
_OUTDOOR_PARTLY_CLOUDY_NIGHT = (
    "云影疏淡，夜色尚可。",
    "月隐云间，晚行无碍。",
    "轻云拂月，夜路从容。",
    "云隙透星，出行皆宜。",
    "夜空微云，晚风温和。",
    "云淡星疏，归途安然。",
    "半云半月，夜色清和。",
    "云过月明，行路安然。",
    "疏云掩月，夜色朦胧。",
    "云影轻移，夜色宜人。",
)
_OUTDOOR_OVERCAST_NIGHT = (
    "云层低垂，夜色沉静。",
    "厚云遮月，夜色昏暗。",
    "天幕阴沉，晚风渐凉。",
    "云色沉沉，夜色安宁。",
    "阴云四合，晚行无碍。",
    "天色微暗，晚风微凉。",
    "阴云不散，步履从容。",
    "夜云低垂，心绪平和。",
    "夜色沉沉，能见度低。",
    "天幕四合，夜色浓重。",
)

#: 天气编号 -> 室外提醒文案池；同组编号指向同一组文案。
_OUTDOOR_SENTENCES: dict[int, tuple[str, ...]] = {
    0: _OUTDOOR_CLEAR,
    1: _OUTDOOR_PARTLY_CLOUDY,
    2: _OUTDOOR_OVERCAST,
    3: _OUTDOOR_SHOWERS,
    4: _OUTDOOR_THUNDER,
    5: _OUTDOOR_HAIL,
    6: _OUTDOOR_MIXED,
    7: _OUTDOOR_DRIZZLE,
    21: _OUTDOOR_DRIZZLE,
    8: _OUTDOOR_MODERATE_RAIN,
    22: _OUTDOOR_MODERATE_RAIN,
    9: _OUTDOOR_HEAVY_RAIN,
    10: _OUTDOOR_HEAVY_RAIN,
    11: _OUTDOOR_HEAVY_RAIN,
    12: _OUTDOOR_HEAVY_RAIN,
    23: _OUTDOOR_HEAVY_RAIN,
    24: _OUTDOOR_HEAVY_RAIN,
    25: _OUTDOOR_HEAVY_RAIN,
    13: _OUTDOOR_SNOW,
    14: _OUTDOOR_SNOW,
    15: _OUTDOOR_SNOW,
    16: _OUTDOOR_SNOW,
    26: _OUTDOOR_SNOW,
    27: _OUTDOOR_SNOW,
    34: _OUTDOOR_SNOW,
    17: _OUTDOOR_BLIZZARD,
    28: _OUTDOOR_BLIZZARD,
    18: _OUTDOOR_FOG,
    35: _OUTDOOR_FOG,
    19: _OUTDOOR_FREEZING_RAIN,
    20: _OUTDOOR_DUST,
    29: _OUTDOOR_DUST,
    30: _OUTDOOR_DUST,
    31: _OUTDOOR_DUST,
    32: _OUTDOOR_WIND,
    33: _OUTDOOR_TORNADO,
    53: _OUTDOOR_HAZE,
}

#: 夜间专用文案；未列出的编号沿用白天的天气现象文案。
_OUTDOOR_NIGHT_SENTENCES: dict[int, tuple[str, ...]] = {
    0: _OUTDOOR_CLEAR_NIGHT,
    1: _OUTDOOR_PARTLY_CLOUDY_NIGHT,
    2: _OUTDOOR_OVERCAST_NIGHT,
}


def outdoor_sentences(canonical: int, night: bool = False) -> tuple[str, ...]:
    """「室外状态」提醒文案池。

    每种天气情境给 10 条同风格的提示，触发提醒时由 QML 随机挑一条；
    晴 / 多云 / 阴在夜间改用夜版文案，其余天气现象与昼夜无关。
    未知编号返回空元组，调用方据此跳过提醒。
    """
    if night:
        return _OUTDOOR_NIGHT_SENTENCES.get(canonical) or _OUTDOOR_SENTENCES.get(
            canonical, ()
        )
    return _OUTDOOR_SENTENCES.get(canonical, ())


def glow_for(canonical: int, night: bool = False) -> tuple[str, float]:
    """主体屏幕的顶部光晕颜色。"""
    if canonical == UNKNOWN:
        return GLOW_UNAVAILABLE
    if is_precipitation(canonical):
        return GLOW_RAIN
    return GLOW_NIGHT if night else GLOW_DAY
