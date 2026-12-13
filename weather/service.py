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
#: 文案会显示在教室大屏上：描述天气为主，建议只作「宜 / 可」的轻声提示，不用祈使句。
_TOMORROW_BIG_DROP_PRECIP_SNOW = (
    "明日风雪骤寒，厚衣正当其时。",
    "明日寒气挟雪，棉衣为宜。",
    "明日风雪添冷，衣着不宜过薄。",
    "明日骤冷有雪，衣袜宜厚。",
    "明日雪落温降，围巾宜备。",
    "明日冷空气至，衣着宜厚。",
    "明日风雪袭来，体感严寒。",
    "明日寒潮带雪，冬装宜备。",
    "明日气温大跌，御寒衣物宜备。",
    "明日雪冷交加，衣帽俱全。",
)
_TOMORROW_BIG_DROP_PRECIP_RAIN = (
    "明日风雨添凉，伞与外套宜备。",
    "明日雨冷齐至，湿冷明显。",
    "明日降温落雨，雨具外套宜备。",
    "明日雨势带寒，衣着宜暖。",
    "明日风雨骤凉，体感偏冷。",
    "明日寒雨将至，外套宜备。",
    "明日冷雨敲窗，气温偏低。",
    "明日降温有雨，雨具宜备。",
    "明日风雨交加，寒意渐重。",
    "明日湿冷来袭，脚下易凉。",
)
_TOMORROW_BIG_RISE_PRECIP_RAIN = (
    "明日雨暖交加，雨具宜备，衣着宜轻。",
    "明日暖中带雨，薄衣配伞为宜。",
    "明日回暖有雨，雨具随身。",
    "明日气温回升，雨里仍凉。",
    "明日暖雨齐来，衣着轻便为宜。",
    "明日升温逢雨，伞可随身。",
    "明日雨中回暖，不必厚装。",
    "明日暖意伴雨，雨具宜携。",
    "明日气温上扬，雨具仍宜随身。",
    "明日雨里回暖，衣着宜稍薄。",
)
_TOMORROW_BIG_RISE_PRECIP_SNOW = (
    "明日暖意回升，衣可稍减。",
    "明日回暖有雪，衣物不宜过厚。",
    "明日气温趋暖，雪中仍冷。",
    "明日暖雪相逢，衣着适中为宜。",
    "明日升温落雪，冷暖交替。",
    "明日寒意略退，雪天仍冷。",
    "明日渐暖微雪，路面湿滑。",
    "明日暖中飘雪，衣着轻暖为宜。",
    "明日气温回暖，雪具宜备。",
    "明日雪随暖至，雪量不大。",
)
_TOMORROW_BIG_DROP = (
    # 作者彩蛋，保留原句，不要按大屏文案规范删改。
    "明日气温骤降，不加衣服冻死你喵。",
    "明日温度大跌，厚衣宜早备。",
    "明日寒风降温，保暖衣物宜备。",
    "明日一场寒潮，寒意逼人。",
    "明日气温跳水，厚外套相宜。",
    "明日凉意骤增，多一件衣物为宜。",
    "明日温差很大，早晚体感偏凉。",
    "明日冷空气到，气温走低。",
    "明日气温直落，保暖尤为要紧。",
    "明日寒意明显，帽子围巾正当时。",
)
_TOMORROW_BIG_RISE = (
    "明日暖意回升，衣可稍减。",
    "明日气温回升，可减一件衣。",
    "明日阳光回暖，轻装可行。",
    "明日暖风拂面，衣不必太厚。",
    "明日升温明显，衣着可灵活增减。",
    "明日暖意融融，衣着宜轻。",
    "明日天气转暖，薄外套相宜。",
    "明日气温抬升，出行舒爽。",
    "明日暖流将至，衣物可减。",
    "明日回暖明显，早晚仍有温差。",
)
_TOMORROW_PRECIP_MIXED = (
    "明日雨雪交加，厚衣雨具皆宜。",
    "明日雨里夹雪，伞与棉衣正当时。",
    "明日雨雪混下，鞋面易湿。",
    "明日雪中带雨，湿冷明显。",
    "明日雨雪同至，路面湿滑。",
    "明日湿冷交加，体感偏寒。",
    "明日雨雪纷飞，行路不易。",
    "明日冷雨夹雪，手足易凉。",
    "明日雪雨难分，湿冷较重。",
    "明日雨雪相伴，路面湿滑阴冷。",
)
_TOMORROW_PRECIP_SNOW = (
    "明日有雪，气温偏低。",
    "明日雪花将落，厚衣宜备。",
    "明日降雪，地面易滑。",
    "明日雪意渐浓，暖装为宜。",
    "明日小雪纷纷，围巾正当时。",
    "明日雪落无声，路面湿滑。",
    "明日有雪，鞋底易滑。",
    "明日雪至天寒，体感寒冷。",
    "明日飘雪，手套宜备。",
    "明日雪景虽好，保暖要紧。",
)
_TOMORROW_PRECIP_RAIN = (
    "明日细雨将至，雨具宜备。",
    "明日有雨，雨具随身。",
    "明日雨点将落，雨具宜早备。",
    "明日淅沥小雨，路面湿滑。",
    "明日阴雨绵绵，雨具宜随身。",
    "明日雨声渐近，空气潮湿。",
    "明日有雨，门窗宜关。",
    "明日小雨飘落，伞可随身。",
    "明日雨意渐浓，空气湿润。",
    "明日有雨，路面易有积水。",
)
_TOMORROW_SMALL_DROP = (
    "明日微凉，衣可加一件。",
    "明日凉意渐生，薄外套相宜。",
    "明日温度小降，长袖为宜。",
    "明日凉意初显，早晚体感偏凉。",
    "明日气温略低，衣着宜略厚。",
    "明日凉风起，外衣宜备一件。",
    "明日小幅降温，早晚温差较大。",
    "明日微凉有风，长袖正当其时。",
    "明日温度下探，外套相宜。",
    "明日稍凉，体感偏清冷。",
)
_TOMORROW_SMALL_RISE = (
    "明日稍暖，衣可略减。",
    "明日温度小升，衣物可薄些。",
    "明日转暖，不必穿得太厚。",
    "明日略有回暖，轻装亦可。",
    "明日气温微升，体感较舒适。",
    "明日稍暖，薄衣相宜。",
    "明日暖意初现，衣着轻便为宜。",
    "明日温度小涨，减一件无妨。",
    "明日小幅回暖，出行舒爽。",
    "明日略暖，早晚仍有凉意。",
)
_TOMORROW_CLEAR = (
    "明日晴光可期，宜出门走走。",
    "明日天朗气清，出行正当时。",
    "明日阳光正好，光景正宜人。",
    "明日碧空如洗，宜外出散步。",
    "明日晴空万里，心境也随之明朗。",
    "明日日暖风和，适宜户外活动。",
    "明日晴光满路，宜早做安排。",
    "明日天气晴好，适合舒展身心。",
    "明日天气晴朗，宜出门舒展。",
    "明日阳光充足，户外正宜。",
)
_TOMORROW_PARTLY_CLOUDY = (
    "明日云影轻移，天气尚可。",
    "明日半晴半云，出行皆宜。",
    "明日云淡风轻，适合走走。",
    "明日晴云相间，风光正好。",
    "明日天有薄云，不碍出行。",
    "明日云来云往，心绪平和。",
    "明日疏云蔽日，气温舒适。",
    "明日云影徘徊，出门无妨。",
    "明日云中见晴，适合外出。",
    "明日轻云浮动，宜自在出行。",
)
_TOMORROW_OVERCAST = (
    "明日天色微沉，气温尚稳。",
    "明日阴云不散，气温平稳。",
    "明日云层低垂，出门无碍。",
    "明日天色沉静，步履从容。",
    "明日阴天无雨，适宜出行。",
    "明日厚云压城，心宽即是晴。",
    "明日天光微暗，外衣可添。",
    "明日云幕低垂，雨意未至。",
    "明日阴而不雨，早晚微凉。",
    "明日云色沉沉，天光黯淡。",
)
_TOMORROW_FOG = (
    "明日晨雾未散，行路宜缓。",
    "明日大雾弥漫，能见度较低。",
    "明日雾色蒙蒙，视野不清。",
    "明日雾锁长街，视物模糊。",
    "明日白雾茫茫，远近难辨。",
    "明日浓雾未开，视野受限。",
    "明日雾霭沉沉，方向难辨。",
    "明日能见度低，景物朦胧。",
    "明日雾里看路，前路不明。",
    "明日雾气氤氲，空气潮湿。",
)
_TOMORROW_HAZE = (
    "明日霾色未清，空气污浊。",
    "明日空气浑浊，能见度低。",
    "明日雾霾仍存，空气欠佳。",
    "明日灰霾漫天，天色灰蒙。",
    "明日霾气凝重，空气沉闷。",
    "明日天色灰蒙，能见度偏低。",
    "明日空气不佳，天色灰暗。",
    "明日霾色沉沉，视野朦胧。",
    "明日雾霾压城，室内为宜。",
    "明日灰霾未散，天色昏黄。",
)
_TOMORROW_DUST = (
    "明日风沙将起，空气干燥。",
    "明日黄沙漫天，能见度低。",
    "明日沙尘来袭，空气浑浊。",
    "明日风沙蔽日，天色昏黄。",
    "明日尘沙迷眼，戴镜为宜。",
    "明日沙尘滚滚，风声较急。",
    "明日土黄满天，天色昏暗。",
    "明日风沙正劲，户外难行。",
    "明日黄沙漫漫，视线受阻。",
    "明日沙尘将至，天色转黄。",
)
_TOMORROW_WIND = (
    "明日风大，行路费力。",
    "明日大风起，帽子易飞。",
    "明日风劲枝摇，坠物易落。",
    "明日狂风阵阵，树枝易折。",
    "明日风势不小，体感偏冷。",
    "明日风大势急，行路不稳。",
    "明日强风过境，危墙易倒。",
    "明日风大物飞，沙尘易起。",
    "明日迎风而行，寒意扑面。",
    "明日大风连连，风声不止。",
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
