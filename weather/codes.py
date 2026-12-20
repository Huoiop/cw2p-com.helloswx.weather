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
#: 文案会显示在教室大屏上：以写景为主，用词中性，避免俚语、夸张与居家向口吻。
_OUTDOOR_CLEAR = (
    "天高云淡，日照清朗。",
    "碧空如洗，长街敞亮。",
    "晴光洒地，万物生光。",
    "风和日暖，远野明朗。",
    "云散天开，曦光满巷。",
    "阳光清透，山色晴好。",
    "晴空万里，光影分明。",
    "暖阳当空，草木含光。",
    "天朗气清，四野明净。",
    "日色融融，万里晴空。",
)
_OUTDOOR_PARTLY_CLOUDY = (
    "云影轻移，明暗相随。",
    "半晴半阴，天色舒平。",
    "薄云蔽日，光影微收。",
    "浮云掠过，日色微隐。",
    "云开见蓝，晴意未散。",
    "轻云漫卷，曦光穿隙。",
    "云层疏落，天光清澈。",
    "日影摇曳，云去云回。",
    "晴云交替，光线轻柔。",
    "疏云遮日，四野微阴。",
)
_OUTDOOR_OVERCAST = (
    "云层低垂，天光微晦。",
    "阴云四合，万物沉静。",
    "浓云蔽日，白昼寂寂。",
    "天色灰白，日影尽隐。",
    "厚云压顶，四野素净。",
    "云幕低沉，雨意未临。",
    "阴而不雨，天色平缓。",
    "重云遮空，光线幽微。",
    "云色沉静，远山隐隐。",
    "阴云密布，天光黯然。",
)
_OUTDOOR_SHOWERS = (
    "阵雨骤来，转眼即歇。",
    "急雨敲檐，去留匆匆。",
    "乌云聚散，雨点忽至。",
    "时雨时晴，街面湿润。",
    "一阵急雨，转瞬收住。",
    "雨脚斜飞，片刻即止。",
    "骤雨打叶，水痕初现。",
    "云过雨落，不久复晴。",
    "阵雨忽至，长街濡湿。",
    "急雨如期，去留难定。",
)
_OUTDOOR_THUNDER = (
    "雷声隐隐，雨势将临。",
    "电闪雷鸣，暴雨倾盆。",
    "乌云翻涌，雷雨交冲。",
    "雷声隆隆，急雨拍窗。",
    "天色骤暗，雷动雨来。",
    "雷鸣阵阵，雨幕渐厚。",
    "电光裂空，风雨正急。",
    "雷声滚滚，街巷沉沉。",
    "风起雷鸣，雨势汹涌。",
    "雷雨骤至，檐水成注。",
)
_OUTDOOR_HAIL = (
    "冰雹骤落，击地有声。",
    "雷雨夹雹，雨脚杂冰。",
    "冰粒砸瓦，石阶溅白。",
    "雹落如豆，街面渐白。",
    "风雨骤至，冰雹随行。",
    "冰粒纷飞，雨势急催。",
    "雷声伴雹，寒气逼人。",
    "雹雨交加，长街湿滑。",
    "冰雹突袭，碎玉四溅。",
    "雹势渐缓，雨声仍密。",
)
_OUTDOOR_MIXED = (
    "雨雪交加，寒意渗衣。",
    "雨中带雪，落地即融。",
    "冷雨飘雪，长街湿滑。",
    "湿雪纷飞，寒气渐重。",
    "雨雪混落，天地寒凉。",
    "雪花遇雨，化作泥泞。",
    "冷雨夹雪，风含寒意。",
    "雨丝裹雪，万物寒凉。",
    "雪落如雨，衣襟渐湿。",
    "雨雪同下，风冷路滑。",
)
_OUTDOOR_DRIZZLE = (
    "细雨如丝，润物无声。",
    "小雨绵绵，街面微湿。",
    "烟雨蒙蒙，远山朦胧。",
    "雨丝斜织，万物濡湿。",
    "细雨轻落，檐滴清响。",
    "微雨沾衣，草木清润。",
    "小雨淅沥，灯影晕开。",
    "细雨飘落，路面泛光。",
    "轻雨无声，水汽弥漫。",
    "雨意柔和，时疏时密。",
)
_OUTDOOR_MODERATE_RAIN = (
    "雨势渐密，雨声连绵。",
    "雨点成线，长街湿滑。",
    "中雨倾落，水花四溅。",
    "雨幕渐厚，远景模糊。",
    "雨声清晰，积水渐生。",
    "密雨敲窗，寒意微凉。",
    "雨脚加快，街巷湿透。",
    "中雨如注，水雾弥漫。",
    "雨势正密，水汽升腾。",
    "霖雨持续，阶前泛流。",
)
_OUTDOOR_HEAVY_RAIN = (
    "大雨滂沱，雨幕茫茫。",
    "暴雨如注，水势急涨。",
    "倾盆大雨，街面成河。",
    "雨声如鼓，风雨交加。",
    "狂雨蔽天，远近难辨。",
    "暴雨倾泻，积水渐深。",
    "大雨如泼，水雾弥漫。",
    "雨势猛烈，长街成溪。",
    "暴雨连天，低洼积水。",
    "急雨如瀑，水漫路沿。",
)
_OUTDOOR_BLIZZARD = (
    "风雪交加，天地苍茫。",
    "暴雪漫天，远近难辨。",
    "狂风裹雪，寒气凛冽。",
    "大雪封路，积雪深厚。",
    "风雪正紧，路迹难寻。",
    "飞雪如狂，天地寒寂。",
    "雪深路滑，行步艰难。",
    "寒风卷雪，街巷掩白。",
    "暴雪来袭，天地混沌。",
    "雪势猛烈，风卷飞白。",
)
_OUTDOOR_SNOW = (
    "雪花纷飞，屋脊渐白。",
    "细雪无声，寒意渐浓。",
    "白雪飘落，天地素净。",
    "雪落如絮，枝头积白。",
    "飞雪漫天，长街素白。",
    "寒风卷雪，天地清冷。",
    "雪色满城，万物失色。",
    "雪花簌簌，远近银白。",
    "大雪纷扬，足迹渐深。",
    "雪意正浓，天地静谧。",
)
_OUTDOOR_FOG = (
    "雾气弥漫，远近朦胧。",
    "大雾锁城，高楼隐没。",
    "白雾茫茫，天地一白。",
    "轻雾笼罩，景物柔和。",
    "雾色沉沉，街巷模糊。",
    "浓雾未散，水汽微凉。",
    "雾海翻涌，轮廓难辨。",
    "薄雾低垂，灯影晕开。",
    "雾气氤氲，前路迷蒙。",
    "浓雾遮野，万象失形。",
)
_OUTDOOR_FREEZING_RAIN = (
    "雨落成冰，长街湿滑。",
    "冻雨过境，枝条结凌。",
    "地面覆冰，步履维艰。",
    "冰壳裹树，寒意凛冽。",
    "雨滴凝霜，路面坚硬。",
    "冻雨连绵，寒意刺骨。",
    "路面如镜，行步艰难。",
    "冷雨结冰，街面光滑。",
    "寒雨成凌，屋檐垂冰。",
    "冻雨袭来，万物封冰。",
)
_OUTDOOR_DUST = (
    "黄沙漫卷，天色昏黄。",
    "风沙蔽日，远景昏暗。",
    "沙尘弥漫，万物蒙尘。",
    "狂风卷沙，远山隐去。",
    "尘土飞扬，风色干涸。",
    "黄沙扑面，天地昏黄。",
    "沙尘滚滚，万物晦暗。",
    "浮尘悬空，街灯黯淡。",
    "沙暴来袭，风声转急。",
    "风沙正盛，天色浑浊。",
)
_OUTDOOR_WIND = (
    "大风骤起，枝叶剧摇。",
    "狂风掠过，风声呼啸。",
    "阵风猛烈，尘沙随行。",
    "劲风拂面，衣角翻飞。",
    "风势突紧，树枝低伏。",
    "强风过境，风声猎猎。",
    "狂风阵阵，长街尘起。",
    "大风不止，吹落残叶。",
    "疾风扫街，寒意扑面。",
    "风声大作，天地动荡。",
)
_OUTDOOR_TORNADO = (
    "狂风肆虐，飞沙走石。",
    "龙卷来袭，风声如吼。",
    "强风卷地，林木摇曳。",
    "风暴骤起，天地变色。",
    "旋风拔地，卷起残木。",
    "狂风呼啸，瓦砾腾空。",
    "强风过境，杂物横飞。",
    "黑云压顶，风势如狂。",
    "暴风旋转，树枝折断。",
    "飓风席卷，万物伏低。",
)
_OUTDOOR_HAZE = (
    "霾色沉沉，天色灰暗。",
    "灰霾弥漫，万物蒙尘。",
    "雾霾未散，远景朦胧。",
    "天空灰蒙，日色黯淡。",
    "霾锁全城，轮廓模糊。",
    "浊气沉闷，不见蓝天。",
    "灰雾笼罩，光线昏黄。",
    "霾气凝重，楼宇隐约。",
    "天地灰浊，远近难辨。",
    "浊气弥漫，风物失色。",
)

#: 晴 / 多云 / 阴的文案带日光意象，夜间改用下面三组；其余天气与昼夜无关。
_OUTDOOR_CLEAR_NIGHT = (
    "夜空清朗，星月分明。",
    "月色如水，晚风微凉。",
    "天幕澄净，疏星闪烁。",
    "皓月当空，街巷明亮。",
    "清夜无云，远山如黛。",
    "星光微明，夜色宁静。",
    "月华满地，树影斑驳。",
    "夜色如洗，天地清冽。",
    "天开云散，星河可见。",
    "月朗星稀，万籁俱寂。",
)
_OUTDOOR_PARTLY_CLOUDY_NIGHT = (
    "云影疏淡，月色朦胧。",
    "月隐云间，时明时暗。",
    "轻云拂月，夜风温和。",
    "云隙透星，夜色沉静。",
    "半云半月，光影柔和。",
    "浮云掠过，星光隐现。",
    "淡云遮月，夜色清浅。",
    "云散月明，晚风轻拂。",
    "夜空微云，轮廓模糊。",
    "云移星露，夜色安宁。",
)
_OUTDOOR_OVERCAST_NIGHT = (
    "厚云遮月，夜色深沉。",
    "云层低垂，不见星光。",
    "天幕阴沉，晚风渐凉。",
    "阴云不散，夜色浓重。",
    "四野昏暗，唯余灯光。",
    "云色沉沉，万籁无声。",
    "夜幕低合，街巷幽深。",
    "浓云蔽夜，天色如墨。",
    "阴云笼罩，星月尽隐。",
    "夜云厚重，风带微凉。",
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
