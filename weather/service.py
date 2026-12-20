"""抓取编排：把提供商返回的 :class:`Snapshot` 整理成 QML 直接可用的数据。"""

from typing import Any
from uuid import uuid4

from PySide6.QtCore import QThread, Signal

from . import codes
from .cities import CityRepository, coordinates_for_city
from .config import WeatherConfig
from .models import CITY, COORDINATES, DailyEntry, Location, Snapshot
from .providers import (
    ProviderError,
    WeatherProvider,
    create,
    get_provider_class,
    provider_classes,
)

#: 分钟级降水最多提前多久提示
MINUTE_HORIZON = 120
#: 逐小时降水最多提前多久提示
HOUR_HORIZON = 12

_SEVERITY_RANK = {"red": 3, "orange": 2, "yellow": 1, "blue": 0}


def location_from_config(config: WeatherConfig) -> Location:
    if not (
        config.city_code or config.latitude is not None or config.longitude is not None
    ):
        cities = getattr(config, "cities", None) or []
        default_id = getattr(config, "default_city_id", "")
        city = next(
            (item for item in cities if str(item.get("id")) == str(default_id)), None
        ) or (cities[0] if cities else None)
        if city:
            return location_from_city(city, config.provider)
    code = config.city_code or ""
    name = ""
    short_name = ""
    mode = config.location_mode or CITY

    # 通过city_code查询城市名称
    if code and mode == CITY:
        repository = repository_for(config.provider)
        if repository is not None:
            row = repository.city_for_code(code)
            name, short_name = (
                str(row.get("name") or ""),
                str(row.get("short_name") or ""),
            )
    # 坐标模式下，优先使用保存的城市名称
    elif (
        mode == COORDINATES
        and config.latitude is not None
        and config.longitude is not None
    ):
        name = config.city_name or f"{config.latitude:.2f}, {config.longitude:.2f}"

    return Location(
        mode=mode,
        code=code,
        name=name,
        short_name=short_name,
        latitude=config.latitude,
        longitude=config.longitude,
    )


def normalize_city(city: dict[str, Any], provider_id: str = "") -> dict[str, Any]:
    """Return a stable, JSON-friendly city record used across providers."""
    record = dict(city or {})
    record.setdefault("id", str(uuid4()))
    record["id"] = str(record["id"])
    record["name"] = str(record.get("name") or "")
    # 短名称（小组件上显示的）缺了就退回长名称
    record["short_name"] = str(record.get("short_name") or "") or record["name"]
    record["mode"] = str(
        record.get("mode") or (COORDINATES if not record.get("code") else CITY)
    )
    if record.get("latitude") is not None:
        record["latitude"] = float(record["latitude"])
    if record.get("longitude") is not None:
        record["longitude"] = float(record["longitude"])
    if record.get("latitude") is None or record.get("longitude") is None:
        coordinates = coordinates_for_city(record["name"])
        if coordinates:
            record["latitude"], record["longitude"] = coordinates
    codes = dict(record.get("provider_codes") or {})
    if provider_id and record.get("code"):
        codes.setdefault(provider_id, str(record["code"]))
    record["provider_codes"] = {
        str(key): str(value) for key, value in codes.items() if value not in (None, "")
    }
    record.pop("code", None)
    return record


def refresh_city_names(
    cities: list[dict[str, Any]], provider_id: str = ""
) -> list[dict[str, Any]]:
    """用城市库里的名字覆盖城市记录的名称（升级老配置时用）。

    老配置里的名字是上一版的格式（「北京 海淀」「北京市」「海淀区」，或者在线搜索来的
    名字），城市库改成长 / 短两套名字之后得按编号重新对一次。对不上的城市原样保留。
    """
    repositories: dict[str, CityRepository] = {}
    for provider_class in provider_classes():
        if provider_class.database:
            repositories[provider_class.id] = CityRepository(provider_class.database)

    refreshed: list[dict[str, Any]] = []
    for city in cities:
        record = dict(city)
        codes = dict(record.get("provider_codes") or {})
        # 先按当前数据源的编号找，找不到再退到其它数据源
        for candidate in ([provider_id] if provider_id in codes else []) + list(codes):
            row = repositories.get(candidate) and repositories[candidate].city_for_code(
                codes[candidate]
            )
            if row:
                record["name"] = str(row["name"])
                record["short_name"] = str(row["short_name"])
                break
        refreshed.append(record)
    return refreshed


def migrate_cities(config: WeatherConfig) -> list[dict[str, Any]]:
    """Migrate the legacy single-location fields into the city list once.

    只在内容真的变了的时候写回 ``config``。CW2 的配置模型每写一个字段都会触发一次
    全量同步（``model_dump`` + ``configChanged``，主窗口里所有绑定在 ``Configs.data``
    上的地方都要重算），实测一次 ~270ms，而写一个没变化的字段和写新字段一样贵。
    这个函数在 ``settings()`` 这类只读路径上也会被调用，所以必须无写入。
    """
    cities = [normalize_city(item, config.provider) for item in (config.cities or [])]
    if not cities and (
        config.city_code or config.city_name or config.latitude is not None
    ):
        legacy_name, legacy_short = config.city_name, ""
        repository = repository_for(config.provider)
        row = (
            repository.city_for_code(config.city_code)
            if repository and config.city_code
            else {}
        )
        if row:
            legacy_name = str(row["name"])
            legacy_short = str(row["short_name"])
        cities = [
            normalize_city(
                {
                    "name": legacy_name,
                    "short_name": legacy_short,
                    "code": config.city_code,
                    "mode": config.location_mode,
                    "latitude": config.latitude,
                    "longitude": config.longitude,
                },
                config.provider,
            )
        ]
    if cities != (config.cities or []):
        config.cities = cities
    if cities and (
        not config.default_city_id
        or config.default_city_id not in {item["id"] for item in cities}
    ):
        config.default_city_id = cities[0]["id"]
    return cities


def city_for_provider(
    city: dict[str, Any], provider_id: str
) -> dict[str, Any] | None:
    """Resolve a normalized city to the current provider's location fields."""
    record = normalize_city(city)
    provider_class = get_provider_class(provider_id)
    has_coordinates = (
        record.get("latitude") is not None and record.get("longitude") is not None
    )
    if (
        record["mode"] == COORDINATES
        and provider_class
        and provider_class.supports_coordinates
        and has_coordinates
    ):
        return record
    code = (record.get("provider_codes") or {}).get(provider_id, "")
    if not code and provider_id:
        repository = repository_for(provider_id)
        if repository and record.get("name"):
            # 只按汉字名查：这条路径在主线程上跑（切换数据源 / 设为默认城市），
            # 不能触发拼音索引构建。
            matches = repository.search_by_name(record["name"], limit=1)
            if matches:
                code = matches[0]["code"]
                record["provider_codes"][provider_id] = str(code)
    if not code:
        if provider_class and provider_class.supports_coordinates and has_coordinates:
            record["mode"] = COORDINATES
            return record
        return None
    record["mode"] = CITY
    record["code"] = str(code)
    return record


def location_from_city(city: dict[str, Any], provider_id: str) -> Location:
    resolved = city_for_provider(city, provider_id)
    if not resolved:
        name = str((city or {}).get("name") or "")
        return Location(
            name=name, short_name=str((city or {}).get("short_name") or "") or name
        )
    return Location(
        mode=str(resolved.get("mode") or CITY),
        code=str(resolved.get("code") or ""),
        name=str(resolved.get("name") or ""),
        short_name=str(resolved.get("short_name") or ""),
        latitude=resolved.get("latitude"),
        longitude=resolved.get("longitude"),
    )


def sync_legacy_location(config: WeatherConfig, city: dict[str, Any] | None) -> None:
    """Keep legacy fields usable for older plugin/widget code and upgrades.

    同样只写真正变化的字段——见 :func:`migrate_cities` 里关于 CW2 配置同步代价的说明。
    """
    if not city:
        legacy = (CITY, "", "", None, None)
    else:
        resolved = city_for_provider(city, config.provider) or normalize_city(city)
        legacy = (
            str(resolved.get("mode") or CITY),
            str(resolved.get("code") or ""),
            str(resolved.get("name") or ""),
            resolved.get("latitude"),
            resolved.get("longitude"),
        )
    current = (
        config.location_mode,
        config.city_code,
        config.city_name,
        config.latitude,
        config.longitude,
    )
    if legacy == current:
        return
    for field, value in zip(
        ("location_mode", "city_code", "city_name", "latitude", "longitude"), legacy
    ):
        if getattr(config, field) != value:
            setattr(config, field, value)


def _format_temperature(value: float | None) -> str:
    if value is None:
        return ""
    return f"{round(value):d}"


def _localized_description(description: str, canonical: int) -> str:
    """优先用数据源的中文描述，否则回落到归一化编号的中文名。"""
    text = (description or "").strip()
    if text and any("一" <= character <= "鿿" for character in text):
        return text
    return codes.canonical_description(canonical) or text


def _description_of(snapshot: Snapshot) -> str:
    return _localized_description(snapshot.description, snapshot.canonical)


#: 明日最高温相对今天变化多少算「大幅」/「普通」
_TOMORROW_BIG_CHANGE = 6
_TOMORROW_SMALL_CHANGE = 3


#: 明日提醒每种情境各 10 条；触发时由 QML 随机挑一条，避免文案重复。
#: 文案会显示在教室大屏上：以写景为主，用词中性，避免俚语、夸张与居家向口吻。
_TOMORROW_BIG_DROP_PRECIP_SNOW = (
    "明日雨雪降温，添衣防滑。",
    "明晨风雪骤寒，注意保暖。",
    "明日骤冷有雪，放慢脚步。",
    "明有冷风夹雪，备好厚衣。",
    "次日寒潮带雪，衣着宜厚。",
    "明日雪落温降，留心脚下。",
    "明昼雨雪交加，保暖防潮。",
    "明日气温骤降，备齐冬装。",
    "明晨寒雪将至，早晚添衣。",
    "次日风雪同行，慢行防滑。",
)
_TOMORROW_BIG_DROP_PRECIP_RAIN = (
    "明日降温有雨，备伞添衣。",
    "明晨冷雨将至，注意保暖。",
    "明日骤凉逢雨，雨具随身。",
    "明有寒潮带雨，防风防湿。",
    "次日风冷雨急，衣着宜厚。",
    "明日阴雨转冷，早晚添衣。",
    "明昼冷雨连绵，保暖防潮。",
    "明日气温骤降，带伞防寒。",
    "明晨雨冷交加，添衣出门。",
    "次日寒雨落定，雨具常备。",
)
_TOMORROW_BIG_RISE_PRECIP_RAIN = (
    "明日回暖有雨，轻装带伞。",
    "明昼升温逢雨，衣着宜轻。",
    "明日暖雨将至，雨具随身。",
    "次日骤暖伴雨，防潮备伞。",
    "明有回温落雨，减衣带伞。",
    "明日暖湿有雨，伞可随身。",
    "明晨气温回升，带伞出门。",
    "明日暖雨相随，轻便出行。",
    "明昼升温降雨，留心路滑。",
    "次日回暖逢雨，薄衣配伞。",
)
_TOMORROW_BIG_RISE_PRECIP_SNOW = (
    "明日回暖微雪，留心脚下。",
    "明昼升温有雪，衣着适中。",
    "明日暖意伴雪，放慢脚步。",
    "次日回温带雪，防滑防潮。",
    "明有雪融路湿，慢行看路。",
    "明日气温回升，轻暖为宜。",
    "明晨回暖飘雪，注意防滑。",
    "明日暖风夹雪，适度减衣。",
    "明昼升温微雪，放缓脚步。",
    "次日暖雪相交，路滑慢行。",
)
_TOMORROW_BIG_DROP = (
    # 作者彩蛋，保留原句，不要按文案规范删改。
    "明日气温骤降，不加衣服冻死你喵。",
    "明有寒潮过境，添衣御寒。",
    "明日大幅降温，早备厚衣。",
    "次日冷空气至，衣着宜厚。",
    "明日寒意渐浓，早晚添衣。",
    "明晨北风渐紧，防风保暖。",
    "明日温度直落，注意防寒。",
    "明有显著降温，备好外套。",
    "明日天色转寒，暖衣出门。",
    "次日寒意陡增，多加衣物。",
)
_TOMORROW_BIG_RISE = (
    "明日显著回暖，衣着宜轻。",
    "明昼气温骤升，适度减衣。",
    "明日回暖明显，轻装出门。",
    "次日暖风渐起，衣衫宜薄。",
    "明日升温较快，轻便出行。",
    "明有明显回温，减衣相宜。",
    "明日气温抬升，早晚留衫。",
    "明晨暖意渐盛，轻装为宜。",
    "明日天气转暖，不必厚重。",
    "次日日色温煦，轻便出门。",
)
_TOMORROW_PRECIP_MIXED = (
    "明日雨雪交加，备伞添衣。",
    "明有冷雨夹雪，防滑保暖。",
    "明日雨雪混落，注意防湿。",
    "次日雪中带雨，放慢脚步。",
    "明日雨雪同至，雨具随身。",
    "明晨冷雨裹雪，留心脚下。",
    "明日雪雨交错，注意防寒。",
    "明有雨雪纷飞，添衣带伞。",
    "明日湿雪飘落，保暖防潮。",
    "次日雨雪相伴，慢行防滑。",
)
_TOMORROW_PRECIP_SNOW = (
    "明日有雪，添衣防滑。",
    "明晨将有降雪，注意保暖。",
    "明日雪落渐厚，放慢脚步。",
    "次日雪意渐浓，衣着宜厚。",
    "明有小雪纷纷，留心脚下。",
    "明日雪花将至，早备暖衣。",
    "明昼飘雪不停，注意防寒。",
    "明日雪至天寒，防风保暖。",
    "明有降雪过程，慢行看路。",
    "次日瑞雪初临，保暖防滑。",
)
_TOMORROW_PRECIP_RAIN = (
    "明日有雨，带伞出行。",
    "明晨细雨将至，雨具随身。",
    "明日阴雨绵绵，防潮备伞。",
    "次日降雨来临，留心积水。",
    "明有雨势渐起，提前带伞。",
    "明日淅沥小雨，慢行看路。",
    "明昼有雨相伴，备好雨具。",
    "明日雨意渐浓，伞不离身。",
    "明有小雨飘落，防滑慢行。",
    "次日雨水将至，记得带伞。",
)
_TOMORROW_SMALL_DROP = (
    "明日微凉，添件外套。",
    "明晨气温略降，早晚添衣。",
    "明日凉意初生，长袖合宜。",
    "次日小幅降温，注意防凉。",
    "明有微风渐凉，外衣随身。",
    "明日凉风初起，薄衫防寒。",
    "明昼温度微降，适度加衣。",
    "明日稍显凉意，长袖为宜。",
    "明有凉意渐显，早晚备衣。",
    "次日气温略低，披件外衣。",
)
_TOMORROW_SMALL_RISE = (
    "明日稍暖，衣着宜轻。",
    "明昼略有回温，适度减衣。",
    "明日温度小升，轻便出门。",
    "次日暖意初现，外衣可收。",
    "明日天气微暖，不必过厚。",
    "明有小幅回温，轻装为宜。",
    "明日气温渐升，早晚留衫。",
    "明晨略暖清和，轻便相宜。",
    "明日暖意渐起，适度减负。",
    "次日微幅转暖，着装宜轻。",
)
_TOMORROW_CLEAR = (
    "明日晴空万里，适合出行。",
    "明昼天朗气清，早点出门。",
    "明日碧空如洗，光景正好。",
    "次日晴光可期，适宜散步。",
    "明有晴日明媚，出门舒心。",
    "明日晴意盎然，心情舒畅。",
    "明晨阳光正好，顺畅出行。",
    "明日天气晴好，适宜外出。",
    "明有暖阳高照，出行合宜。",
    "次日晴朗无云，轻松出行。",
)
_TOMORROW_PARTLY_CLOUDY = (
    "明日多云，出行合宜。",
    "明昼半晴半阴，光景柔和。",
    "明日薄云蔽日，适宜散步。",
    "次日晴云相间，出门舒适。",
    "明有云淡风轻，轻松出行。",
    "明日天有浮云，早点出门。",
    "明晨疏云遮日，出行无碍。",
    "明日云开见晴，适宜外出。",
    "明有云层疏朗，漫步正好。",
    "次日轻云浮动，自在出行。",
)
_TOMORROW_OVERCAST = (
    "明日阴云不散，早晚微凉。",
    "明晨天色微暗，外衣随身。",
    "明日阴天无雨，适宜出行。",
    "次日天色灰白，略添外衣。",
    "明有厚云遮日，早晚添衣。",
    "明日云幕低沉，出门无碍。",
    "明晨重云蔽空，注意防凉。",
    "明日阴云四合，外衣备好。",
    "明有天色略沉，稳步出行。",
    "次日云色沉静，薄衣相伴。",
)
_TOMORROW_FOG = (
    "明日有雾，慢行看路。",
    "明晨大雾弥漫，早起留余。",
    "明日白雾茫茫，放慢脚步。",
    "次日雾色蒙蒙，留心脚下。",
    "明有浓雾锁城，注意安全。",
    "明日薄雾低垂，缓步前行。",
    "明晨雾气未散，留意路口。",
    "明日雾霭沉沉，稳步慢行。",
    "明有晨雾笼罩，早行留心。",
    "次日雾气氤氲，慢行看路。",
)
_TOMORROW_HAZE = (
    "明日有霾，戴好口罩。",
    "明晨灰霾未散，室内为宜。",
    "明日浊气弥漫，注意防护。",
    "次日霾色沉沉，少去户外。",
    "明有雾霾持续，减少外出。",
    "明日灰雾笼罩，口罩随身。",
    "明昼霾气凝重，关好门窗。",
    "明日空气浑浊，护好口鼻。",
    "明有浊气沉闷，早点归家。",
    "次日灰霾压城，室内为宜。",
)
_TOMORROW_DUST = (
    "明日有沙尘，戴好口罩。",
    "明晨风沙将起，关好门窗。",
    "明日黄沙漫天，少去户外。",
    "次日沙尘来袭，注意防护。",
    "明有浮尘悬空，口罩随身。",
    "明日风沙蔽日，室内为宜。",
    "明昼沙尘滚滚，护好口鼻。",
    "明日土黄满天，减少外出。",
    "明有风沙正劲，防风防尘。",
    "次日沙尘将至，早点归家。",
)
_TOMORROW_WIND = (
    "明日有大风，防风保暖。",
    "明晨风声呼啸，关好门窗。",
    "明日狂风阵阵，留意坠物。",
    "次日大风过境，收好杂物。",
    "明有风力强劲，放慢脚步。",
    "明日阵风猛烈，避开高处。",
    "明昼强风持续，护好衣帽。",
    "明日风势不小，注意防风。",
    "明有大风不止，防风防尘。",
    "次日疾风掠过，小心慢行。",
)


def _tomorrow_weather_texts(canonical: int) -> tuple[str, ...]:
    """没有明显升降温、也没有降水时的明日天气文案池。"""
    if canonical == 0:
        return _TOMORROW_CLEAR
    if canonical == 1:
        return _TOMORROW_PARTLY_CLOUDY
    if canonical == 2:
        return _TOMORROW_OVERCAST
    if codes.is_fog(canonical):
        return _TOMORROW_FOG
    if codes.is_haze(canonical):
        return _TOMORROW_HAZE
    if codes.is_dust(canonical):
        return _TOMORROW_DUST
    if canonical in (32, 33):
        return _TOMORROW_WIND
    return ()


def _tomorrow_texts(tomorrow: DailyEntry, today_high: float | None) -> tuple[str, ...]:
    """按「降水 + 大幅温度变化 > 降水 > 大幅温度变化 > 普通温度变化 > 天气」选文案池。"""
    canonical = tomorrow.canonical
    precipitating = codes.is_precipitation(canonical)
    snowing = codes.is_snow(canonical)
    mixed = codes.is_mixed_precipitation(canonical)

    big_drop = big_rise = small_drop = small_rise = False
    if tomorrow.temp_high is not None and today_high is not None:
        delta = tomorrow.temp_high - today_high
        if delta <= -_TOMORROW_BIG_CHANGE:
            big_drop = True
        elif delta >= _TOMORROW_BIG_CHANGE:
            big_rise = True
        elif delta <= -_TOMORROW_SMALL_CHANGE:
            small_drop = True
        elif delta >= _TOMORROW_SMALL_CHANGE:
            small_rise = True

    if big_drop and precipitating:
        return (
            _TOMORROW_BIG_DROP_PRECIP_SNOW
            if snowing or mixed
            else _TOMORROW_BIG_DROP_PRECIP_RAIN
        )
    if big_rise and precipitating:
        return (
            _TOMORROW_BIG_RISE_PRECIP_SNOW
            if snowing or mixed
            else _TOMORROW_BIG_RISE_PRECIP_RAIN
        )
    if big_drop:
        return _TOMORROW_BIG_DROP
    if big_rise:
        return _TOMORROW_BIG_RISE
    if precipitating:
        if mixed:
            return _TOMORROW_PRECIP_MIXED
        if snowing:
            return _TOMORROW_PRECIP_SNOW
        return _TOMORROW_PRECIP_RAIN
    if small_drop:
        return _TOMORROW_SMALL_DROP
    if small_rise:
        return _TOMORROW_SMALL_RISE
    return _tomorrow_weather_texts(canonical)


def _tomorrow_screen(
    tomorrow: DailyEntry | None, today_high: float | None
) -> dict[str, Any]:
    """构造「明日天气」提醒：正文保持单行，描述与温度供标题拼接。"""
    if tomorrow is None:
        return {"available": False}
    texts = _tomorrow_texts(tomorrow, today_high)
    if not texts:
        return {"available": False}

    slug = codes.icon_slug(tomorrow.canonical, False)
    colour, alpha = codes.glow_for(tomorrow.canonical, False)
    screen = {
        "available": True,
        "texts": list(texts),
        "description": _localized_description(tomorrow.description, tomorrow.canonical),
        "temperatureHigh": _format_temperature(tomorrow.temp_high),
        "temperatureLow": _format_temperature(tomorrow.temp_low),
        "precipitating": codes.is_precipitation(tomorrow.canonical),
        "glowColor": colour,
        "glowAlpha": alpha,
    }
    screen.update(codes.icon_visual(slug))
    return screen


def _precipitation_screen(snapshot: Snapshot) -> dict[str, Any] | None:
    """计算「降水预报」屏幕。"""
    raining_now = codes.is_precipitation(snapshot.canonical)

    change_in: int | None = None
    unit = ""
    upcoming = snapshot.canonical
    change_in_minutes: int | None = None  # 保存实际分钟数用于判断

    series = snapshot.minutely
    if series and series.values:
        raining_now = series.values[0] > 0
        for index, value in enumerate(series.values):
            if (value > 0) != raining_now:
                minutes = index * series.step
                if 0 < minutes <= MINUTE_HORIZON:
                    change_in_minutes = minutes
                    # 1小时内：精确到分钟
                    if minutes <= 60:
                        change_in, unit = minutes, "分钟后"
                    # 1-2小时：模糊描述
                    elif minutes <= 90:
                        change_in, unit = 1.5, "小时后"
                    else:
                        change_in, unit = 2, "小时后"
                break

    # 只在分钟级数据无结果时才使用小时级数据，且限制在2小时内
    if change_in is None and snapshot.hourly:
        for index, entry in enumerate(snapshot.hourly):
            state = entry.precipitating
            if state is None:
                state = codes.is_precipitation(entry.canonical)
            if state != raining_now:
                hours = max(index, 1)
                if hours <= 2:  # 只显示2小时内的降水预报
                    change_in_minutes = hours * 60
                    # 1小时用模糊描述
                    if hours == 1:
                        change_in, unit = 1, "小时后"
                    # 2小时用模糊描述
                    else:
                        change_in, unit = 2, "小时后"
                    upcoming = entry.canonical
                break

    if change_in is None:
        return None

    starting = not raining_now
    snowing = upcoming in (13, 14, 15, 16, 17, 26, 27, 28, 34)

    # 生成标题和描述
    if starting:
        # 即将开始降水
        title = "降水预报"
    else:
        # 降水即将结束
        if change_in_minutes and change_in_minutes <= 60:
            # 距离结束1小时内，显示"X分钟内雨渐停"
            title = "降水预报"
            change_in, unit = (
                change_in_minutes,
                "分钟内雨渐停" if not snowing else "分钟内雪渐停",
            )
        else:
            # 距离结束1小时外，不显示
            return None

    slug = "snow" if snowing else "rain"

    colour, alpha = codes.GLOW_RAIN
    screen = {
        "active": True,
        "title": title,
        "value": str(change_in),
        "unit": unit,
        "badgeIconPath": codes.icon_path(slug),
        "badgeIconScale": codes.icon_scale(slug),
        "glowColor": colour,
        "glowAlpha": alpha,
    }
    screen.update(codes.icon_visual(slug))
    return screen


def _alert_screen(snapshot: Snapshot) -> dict[str, Any] | None:
    if not snapshot.alerts:
        return None

    alert = max(
        snapshot.alerts,
        key=lambda item: _SEVERITY_RANK.get(item.get("severity", "yellow"), 1),
    )

    severity = alert.get("severity", "yellow")
    colour, alpha = codes.SEVERITY_GLOW.get(severity, codes.SEVERITY_GLOW["yellow"])
    slug = codes.SEVERITY_ICON.get(severity, "code-yellow")
    screen = {
        "active": True,
        "title": alert.get("title", ""),
        "severity": severity,
        "text": alert.get("text", ""),
        "metrics": alert.get("metrics") or [],
        "badgeIconPath": codes.icon_path(slug),
        "badgeIconScale": codes.icon_scale(slug),
        "glowColor": colour,
        "glowAlpha": alpha,
    }
    screen.update(codes.icon_visual(slug))
    return screen


def build_payload(
    snapshot: Snapshot | None,
    location: Location,
    provider: WeatherProvider | None,
    error: str = "",
) -> dict[str, Any]:
    """构造 QML 使用的数据字典。"""
    if snapshot is None:
        colour, alpha = codes.GLOW_UNAVAILABLE
        payload = {
            "available": False,
            "error": error or "天气数据不可用",
            "city": location.label,
            "description": "",
            "temperature": "",
            "glowColor": colour,
            "glowAlpha": alpha,
            "precipitation": {"active": False},
            "alert": {"active": False},
            "hourly": [],
            "outdoorTexts": [],
            "tomorrow": {"available": False},
        }
        payload.update(codes.icon_visual("code-yellow"))
        return payload

    colour, alpha = codes.glow_for(snapshot.canonical, snapshot.night)
    hourly: list[dict[str, object]] = []
    for entry in snapshot.hourly[:3]:
        item: dict[str, object] = {
            "temperature": _format_temperature(entry.temperature)
        }
        item.update(codes.icon_visual(codes.icon_slug(entry.canonical, entry.night)))
        hourly.append(item)

    payload = {
        "available": True,
        "error": "",
        "city": snapshot.city or location.label,
        "description": _description_of(snapshot),
        "temperature": _format_temperature(snapshot.temperature),
        "temperatureHigh": _format_temperature(snapshot.temp_high),
        "temperatureLow": _format_temperature(snapshot.temp_low),
        "night": snapshot.night,
        "glowColor": colour,
        "glowAlpha": alpha,
        "hourly": hourly,
        "precipitation": _precipitation_screen(snapshot) or {"active": False},
        "alert": _alert_screen(snapshot) or {"active": False},
        "outdoorTexts": list(codes.outdoor_sentences(snapshot.canonical, snapshot.night)),
        "tomorrow": _tomorrow_screen(snapshot.tomorrow, snapshot.temp_high),
    }
    payload.update(
        codes.icon_visual(codes.icon_slug(snapshot.canonical, snapshot.night))
    )
    return payload


class FetchWorker(QThread):
    """在后台线程抓取天气，完成后发出 :attr:`finishedWith`。"""

    finishedWith = Signal(dict)

    def __init__(self, provider: WeatherProvider, location: Location, parent=None):
        super().__init__(parent)
        self._provider = provider
        self._location = location

    def run(self) -> None:
        try:
            if self.isInterruptionRequested():
                return
            snapshot = self._provider.fetch(self._location)
            payload = build_payload(snapshot, self._location, self._provider)
        except ProviderError as error:
            payload = build_payload(None, self._location, self._provider, str(error))
        except Exception as error:  # noqa: BLE001 - 提供商解析异常不应让线程崩溃
            payload = build_payload(
                None, self._location, self._provider, f"解析失败：{error}"
            )
        if not self.isInterruptionRequested():
            self.finishedWith.emit(payload)


def describe_providers() -> list[dict[str, Any]]:
    """给设置页用的提供商清单。"""
    return [
        {
            "id": provider_class.id,
            "name": provider_class.name,
            "requiresKey": provider_class.requires_key,
            "supportsCoordinates": provider_class.supports_coordinates,
            "supportsAlerts": provider_class.supports_alerts,
            "hasCityList": bool(provider_class.database),
            "onlineSearch": not provider_class.database,
        }
        for provider_class in provider_classes()
    ]


def repository_for(provider_id: str) -> CityRepository | None:
    provider_class = get_provider_class(provider_id)
    if provider_class is None or not provider_class.database:
        return None
    return CityRepository(provider_class.database)


def make_provider(config: WeatherConfig) -> WeatherProvider | None:
    return create(
        config.provider, api_key=(config.api_keys or {}).get(config.provider, "")
    )


def resolve_auto_location(
    provider_id: str, fix: dict[str, Any]
) -> dict[str, Any] | None:
    """把 IP 粗定位结果落到当前数据源能用的位置上。

    有内置城市库的数据源要按城市名查出自己的编号；
    只认坐标的数据源直接用经纬度。都不行就返回 ``None``。
    """
    latitude = fix.get("latitude")
    longitude = fix.get("longitude")
    if latitude is None or longitude is None:
        return None

    name = str(fix.get("name") or "").strip()
    repository = repository_for(provider_id)
    if repository is not None and name:
        matches = repository.search(name, limit=1)
        if matches:
            return {
                "mode": CITY,
                "code": matches[0]["code"],
                "name": matches[0]["name"],
                "short_name": matches[0]["short_name"],
                "latitude": latitude,
                "longitude": longitude,
            }

    provider_class = get_provider_class(provider_id)
    if provider_class is not None and provider_class.supports_coordinates:
        return {
            "mode": COORDINATES,
            "code": "",
            "name": name or f"{latitude:.2f}, {longitude:.2f}",
            "latitude": latitude,
            "longitude": longitude,
        }
    return None
