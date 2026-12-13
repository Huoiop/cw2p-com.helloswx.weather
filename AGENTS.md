# AGENTS.md

本文件写给在本仓库里工作的 AI / 人类贡献者。它只记录「看代码猜不出来、改错会出事」的信息；
具体实现以源码为准。

**维护要求**：每次完成会影响架构、命令、约定、数据格式或已知坑的改动后，请同步更新本文件，
不要让它落后于实现；过时的条目应直接修正或删除。

## 项目是什么

Class Widgets 2 的天气插件（本仓库是 Huoiop 修改版）：

- 后端：Python 3.12–3.13，入口 `main.py` 的 `Plugin(CW2Plugin)`。
- 前端：QML（Qt 6 / PySide6 / RinUI），提供小组件、小组件设置、插件设置页。
- 能力：实时天气、未来 3 小时、降水预报、天气预警、到点提醒（室外状态 / 明日天气）、
  多城市、多天气数据源、按 IP 自动定位。
- 不引入运行时网络库，HTTP 统一走标准库 `urllib`（见 `weather/http.py`）。

## 常用命令

Windows 下虚拟环境通常是 `.venv\Scripts\python.exe`，Linux / macOS 是 `.venv/bin/python`。
下面用 `python` 代指当前解释器。

```bash
# 安装（二选一）
uv sync                      # 使用仓库里的 uv.lock，含 dev 依赖组
pip install -e .             # release 工作流用的方式

# 后端冒烟测试（不需要 Class Widgets 本体）
python tools/smoke_test.py

# 设置页 / QML 交互测试（需要本机装有 Class Widgets 2 开发环境，见下文）
QT_QPA_PLATFORM=offscreen python tools/settings_harness.py
# PowerShell:
$env:QT_QPA_PLATFORM="offscreen"; python tools/settings_harness.py

# Lint
ruff check .
```

打包（需要 `cw-plugin-pack`，由 `class-widgets-sdk` 提供）：

```bash
cw-plugin-pack                  # 生成 .cwplugin
cw-plugin-pack --format zip     # 生成 .zip
```

**每次完成代码改动后都要重新打包**，产物放 `dist/`（已 gitignore）。文件名跟
`cwplugin.json` 的 id 走：`dist/com.helloswx.weather.huoiop.cwplugin` /
`dist/com.helloswx.weather.huoiop.zip`。

本机 `cw-plugin-pack` 不在 PATH 时，用 CW2 冻结环境里的 SDK 工具。只把 `ClassWidgets`
包复制到临时目录，避免 `libs` 里的 pydantic 遮住 venv 自带的版本；同时需要 UTF-8 输出
和能访问 PyPI 的 index：

```bash
cp -r "<cw_dev1129>/data/plugins/com.helloswx.weather.huoiop/libs/ClassWidgets" /tmp/cwsdk/
PYTHONPATH=/tmp/cwsdk PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
PIP_INDEX_URL=https://pypi.org/simple \
python -m ClassWidgets.SDK.tools.packager . \
  -o dist/com.helloswx.weather.huoiop.cwplugin
```

加 `--format zip -o dist/com.helloswx.weather.huoiop.zip` 生成 zip 版本，两个格式都更新。

发布走 `.github/workflows/release.yml`：推送 `v*.*.*` tag，或手动触发 workflow 并填版本号。
工作流在 CI 里把 tag 版本写进打包用的 `cwplugin.json`，**不会提交回仓库**；不要手动改仓库里的
版本号去「对齐」tag。CI 只发 GitHub Release，不发布到插件广场（见 workflow 里的注释）。

## 目录结构

```text
main.py                     # 插件入口：注册 widget / 设置页、刷新调度、异步任务、定位
weather/
  service.py                # 抓取编排、payload 构造、城市规范化 / 迁移、FetchWorker
  providers/                # 天气数据源，每个文件一个 @register 的 Provider
  cities.py                 # SQLite 城市库查询 + 拼音索引（区分主线程轻量查询/工作线程重量查询）
  codes.py                  # 天气代码归一化、Meteocons 图标映射、光晕、提醒文案
  alerts.py                 # 各源预警归一化、从正文解析指标
  config.py                 # WeatherConfig（CW2 ConfigBaseModel）
  schedule.py               # 课表运行时事件（课间 / 放学）判定，纯 Python
  models.py                 # Location / Snapshot / HourlyEntry 等 dataclass
  geolocate.py              # IP 粗定位
  http.py                   # stdlib urllib JSON 请求
qml/
  WeatherWidget.qml         # 小组件：屏幕轮播、到点提醒、点击刷新
  WidgetSettings.qml        # 小组件自己的设置
  SettingsPage.qml          # 插件设置页（数据源 / Key / 城市 / 刷新）
  CityDialog.qml            # 添加城市对话框
  components/               # CityClip、GlowBackground、NoticeTimesEditor、Numeral、WeatherIcon
data/
  xiaomi_weather.db         # 小米城市库（和风也用这个库）
  amap_weather.db           # 高德城市库（腾讯也用这个库）
  city_pinyin.json          # 离线拼音表（生成物，勿手改）
  *_status.json             # 各数据源天气代码 -> 归一化编号 / 中文描述
assets/
  lottie/                   # Meteocons Lottie + metrics.json（生成物）
  sprite_sheets/            # 预渲染雪碧图（可选产物）
tools/                      # 开发期脚本，不随插件运行时调用
```

## 架构与一次刷新

1. `Plugin.on_load()` 注册 `WeatherConfig`、小组件、设置页，启动刷新定时器，并在后台预热城市索引。
2. `Plugin.refresh()` 为每个城市创建一个 `service.FetchWorker`（`QThread`），并发抓取；
   每个 worker 跑一次完整的「请求 → 解析 → `build_payload()`」。
3. `build_payload()` 把 `Snapshot` 变成 QML 直接可用的 dict：主体温度 / 图标 / 光晕、
   `hourly`、`precipitation`、`alert`、`outdoorTexts`、`tomorrow`（明日文案池在 `tomorrow.texts`）。
4. 结果通过信号回到 GUI 线程，按城市 id 存进 `_city_payloads`；`data` 始终代表默认城市。
5. QML 通过 `backend.data`、`backend.dataForCity(cityId)`、`backend.refresh()` 等读取 / 操作。

设置页是另一套异步接口：`providers()` / `settings()` 同步返回，省份、城市列表、搜索走
`BackgroundTasks`，结果分别由 `provincesLoaded` / `cityListLoaded` / `citiesFound` 信号回传。
信号里带 `providerId`，用于丢弃「切换数据源之后迟到的结果」。

## 铁律

### 1. GUI 线程只做「发请求 + 收信号」

会阻塞的活儿一律交给后台：

- 在线搜索、城市库重量查询、逆地理编码、IP 定位 → `BackgroundTasks`（按 key 单飞，旧结果丢弃）。
- 天气抓取 → `service.FetchWorker`（每个城市一个线程）。

`weather/cities.py` 里的查询分两类，别混：

- 主线程可调用（毫秒级）：`provinces()`、`search_by_name()`、`city_for_code()`、`name_for_code()`、`popular()`。
- **只允许工作线程**（会建全库索引 / 读拼音表）：`warm_up()`、`cities()`、`search()`。

新增 QML 可调用的槽时，先问一句：这个槽会不会读全库、发网络请求或导入重模块？会的话必须异步。

### 2. 配置写入要合并、要跳过没变化的

CW2 的 `ConfigBaseModel.__setattr__` 每写一个字段都会做一次全量同步
（`model_dump()` + `configChanged.emit()`，实测 ~270ms）。所以：

- 一次操作里的多次写入必须包在 `Plugin._config_batch()` 里。
- 只读路径（`settings()`、`defaultCityId()`、`migrate_cities()` 等）不能产生配置写入。
- 写之前先比较：`migrate_cities()` / `sync_legacy_location()` 已经是这个模式的范例。
- 写完后需要通知界面时，用插件自己的 `configChanged.emit()`，不要依赖 CW2 的同步时机。

### 3. 控制导入成本

插件和 CW2 主窗口同进程，导入重模块会抢 GIL、造成可见卡顿：

- 不要为了省事把 `pypinyin`、Lottie 渲染之类的东西放到模块导入路径或主线程热点上。
- 拼音表已经离线生成在 `data/city_pinyin.json`；`pypinyin` 只在表里缺名字时兜底导入。
- HTTP 用 `weather/http.py`，不要新增 `requests` / `httpx` 等运行时依赖。

### 4. 兼容旧配置

`WeatherConfig` 同时保留单城市旧字段（`location_mode` / `city_code` / `city_name` /
`latitude` / `longitude`）和新的 `cities` / `default_city_id`。升级逻辑在
`service.migrate_cities()`、`service.refresh_city_names()`、`service.sync_legacy_location()`：

- 可以删字段，但必须先把迁移路径补全，并确认老配置升级后城市不丢。
- `located_once` 决定是否首次安装自动 IP 定位；切换数据源会保留该标记，强迫用户手动重选。

## 新增 / 修改天气数据源

数据源注册表在 `weather/providers/`，设置页顺序由 `providers/__init__.py` 的导入顺序决定
（当前为高德、Open-Meteo、腾讯、和风、小米）。

| id | 名称 | Key | 坐标 | 城市库 | 预警 |
| --- | --- | --- | --- | --- | --- |
| `xiaomi_weather` | 小米天气 | 否 | 是 | `xiaomi_weather.db` | 是 |
| `open_meteo` | Open-Meteo | 否 | 是 | 无（在线搜索） | 否 |
| `qweather` | 和风天气 | 是 | 是 | `xiaomi_weather.db` | 是 |
| `amap_weather` | 高德天气 | 是 | 否 | `amap_weather.db` | 否 |
| `qq_weather` | 腾讯天气 | 是 | 否 | `amap_weather.db` | 否 |

新增一个源的最小步骤：

1. 在 `weather/providers/` 新建模块，继承 `WeatherProvider`，用 `@register` 注册。
2. 声明 `id` / `name` / `database` / `supports_coordinates` / `requires_key` / `supports_alerts`。
3. 实现 `fetch(location) -> Snapshot`；失败抛 `ProviderError`，不要抛裸异常。
4. 只有需要在线城市搜索的源才实现 `search_cities()`；有内置城市库的源不用。
5. 在 `providers/__init__.py` 里导入新模块（保证注册副作用）。
6. 在 `data/` 放对应的 `*_status.json`，用 `codes.status_table()` 做归一化；
   只返回中文描述的源用 `canonical_from_text()`。
7. 在 `tools/smoke_test.py` 补检查（至少注册表数量、城市库存在、归一化映射）。
8. `requires_key=True` 的源要确认设置页会显示 API Key 卡片，且 `refresh()` 会给出
   「未填写 API Key」的不可用状态。

## 天气代码与文案

- 归一化编号以 `data/xiaomi_weather_status.json` 为基准（0 晴 / 1 多云 / 2 阴 / … / 99 未知）。
- 图标映射、光晕颜色、降水 / 雾 / 霾 / 沙尘判定都在 `weather/codes.py`；新增编号要同时补
  `_METEOCONS`、必要时的 `_PRECIPITATION` 等集合，并确认对应 Lottie 文件存在。
- 「室外状态」「明日天气」文案（`codes.outdoor_sentences()`、`service._tomorrow_texts()`）
  有意写成简短、偏古雅的固定风格，修改前先确认产品意图，不要顺手改成公文体。
  这些文案会显示在教室大屏上，用词要中性克制：避免俚语、夸张、居家向建议和个人化口吻；
  也不要假设学生有「行程」「晨练」「晒衣」之类的个人安排，提醒应能对上教室里的实际场景。
  句式以陈述天气为主，建议只保留「宜 / 可」这类轻声措辞；不要用祈使句（「带伞」「添衣」
  「慢行」）或「活动照旧 / 诸事照常」式的通知口吻。「可」要用得自然（如「衣可稍减」
  「檐下可歇」），不要机械地加在「随身」这类状态词前；也避免「正用得着」「更合适」等口语。
  唯一例外是「明日气温骤降，不加衣服冻死你喵」——作者有意保留的彩蛋，不要删改。
  每种情境都是一组 10 条文案池，**不要改回单条**；payload 只传文案池，随机选取在 QML 里做，
  这样每次触发都能换一句。
- 晴 / 多云 / 阴的白天文案带日光意象，夜间改用 `_OUTDOOR_*_NIGHT` 池；
  `outdoor_sentences(canonical, night)` 会优先取夜版，其余天气现象与昼夜无关，复用白天池。
- 预警归一化在 `weather/alerts.py`：等级别名、标题整理、从正文解析「N 小时内 / ≥X 单位」。
  解析不出指标时返回空列表，界面会退回显示当前温度。

## QML 约定

- 设置页和小组件设置里，**读配置用函数 / `Component.onCompleted`，写配置调用后端槽或直接写
  `settings`，不要做属性双向绑定**——配置回流会把用户刚做的选择顶掉。
- `SettingsPage.qml` 用 `syncingControls` 防止程序化设置 `currentIndex` 时触发 `setProvider`。
- 刷新相关信号会连着发多次，设置页用 `requestReload(full)` + 0ms Timer 合并成一次。
- 下拉框要用带 `textRole` 的 `ListModel`；直接传普通数组会得到空白项。
- Tooltip 必须写成 `ToolTip { ... }` 子对象，不要用 `ToolTip.text` 附加属性；否则拿到的是
  Qt 自带的样式而不是 RinUI 的。
- `SpinBox` 的 `valueModified` 早于 `value` 更新，写回配置要 `Qt.callLater(...)` 读最终值
  （否则会少存一格，历史 bug 见 `fbcaa5e`）。
- 到点提醒的时间配置是 `["HH:MM", ...]` 数组；QML 同时兼容旧的逗号分隔字符串。
  提醒时长 `notice_seconds` 限制在 5–180 秒。
- 课间 / 放学提醒由 CW2 `PluginAPI.runtime`（SDK ≥0.7.0）驱动：
  `weather/schedule.py` 的 `ScheduleNoticeTracker` 把 `current_entry` 变化解析成
  `break` / `dismissal` 事件，`main.py` 通过 `breakDetected` / `dismissalDetected`
  信号发给 QML。阈值与开关是小组件设置（`break_notice_enabled` /
  `break_notice_minutes` / `dismissal_notice_enabled`），阈值过滤和提醒排程都在 QML。
  最后一节课只发 `dismissal`，不发 `break`。
- 自动事件与手动 HH:MM 共用 `outdoorNoticeFired` / `tomorrowNoticeFired` 分钟级去重：
  同一时刻同类提醒只播一次；当前天气与明日天气撞车时明日优先。
- 到点提醒的标题会带具体天气（`当前天气 · 阵雨 18℃` / `明日天气 · 小雨 16~20℃`）：
  当前天气取 payload 的 `description` + `temperature`，明日天气取 `tomorrow` 里的
  `description` / `temperatureLow` / `temperatureHigh`（区间显示为最低~最高）。
- 提醒正文来自文案池（`outdoorTexts` / `tomorrow.texts`），每次触发由
  `WeatherWidget.pickVariant()` 随机挑一条，并避免与上一次相同；后端不负责随机。
- 图标路径必须是以 `file://` 开头的 URI（`codes.icon_path()` 负责），qt-lottie 只认本地文件 URI。

新增小组件设置时，三处一起改：

1. `main.py` 的 `WIDGET_DEFAULTS`；
2. `qml/WidgetSettings.qml` 里的控件与写回；
3. `qml/WeatherWidget.qml` 里的读取与展示。

`WidgetSettings.qml` 按「显示 / 屏幕轮播 / 定时提醒 / 自动提醒」分组，组标题用
`Typography.BodyStrong`（与 `SettingsPage.qml` 一致）；新设置项放进对应分组，
不要平铺到末尾。跨分组的开关（如「提醒显示时长」）放在它主要服务的分组里。

## 城市库与生成物

`data/*.db` 来自 Class Widgets，但**城市名已被本仓库重写**：

```text
provinces(_id, name)
citys(_id, province_id, raw_name, name, short_name, city_num)
```

- `name` 是长名称（`北京海淀`，列表 / CityClip 用）。
- `short_name` 是短名称（`海淀区`，只给小组件显示）。

重新生成流程（顺序不能反）：

```bash
python tools/build_city_names.py     # 重写长 / 短名称，修正高德库省份错位
python tools/build_city_pinyin.py    # 生成 data/city_pinyin.json
```

跑完两个脚本后，用 `tools/smoke_test.py` 验证城市数量、搜索和代码反查。

图标相关：

```bash
python tools/fix_lottie_scale.py     # 修复 rlottie 丢图层的预警图标
python tools/build_icon_metrics.py   # 重新生成 assets/lottie/metrics.json
node tools/render_sprites.mjs        # 可选：重新渲染雪碧图（需要 Node + Chrome + lottie-web）
```

`metrics.json`、`city_pinyin.json` 都是生成物，不要手改；改了 Lottie 或城市库后按上面的顺序重跑。

## 本机 CW2 源码

本机调试用的 CW2 源码 / 开发环境在 `D:\Huoiop 项目\CW2`（git 仓库；Windows venv 为
`.venv\Scripts\python.exe`，QML 在 `src\qml`，RinUI 在 `.venv\Lib\site-packages`）。
另有一份冻结版 CW2 在 `C:\Users\hutao\Desktop\cw_dev1129`，打包用的 SDK 工具在它的
`data\plugins\com.helloswx.weather.huoiop\libs\ClassWidgets` 下。
查 CW2 本体行为或插件 API 时直接读这里的源码，别靠猜：

- `src\core\plugin\components.py`、`src\core\plugin\models.py`：插件 API（`PluginAPI` /
  `RuntimeAPI` / `NotificationAPI` 等）与 payload 定义。
- `src\core\schedule\runtime.py`、`model.py`、`service.py`：课表运行时、`EntryType`、
  `current_status` / `current_entry` / `remaining_time` 的计算语义。
- `src\core\notification\*.py`：通知 Provider 与 dispatch 流程。

`tools/settings_harness.py` 会自动在 `~/Class-Widgets-2` 和 `D:\Huoiop 项目\CW2`
之间寻找开发环境，也可以用环境变量 `CW2_ROOT` 指定。

## 测试

没有 pytest 套件，验证靠两个脚本：

- `tools/smoke_test.py`：不依赖 CW2 本体，用 pydantic 顶替 `ClassWidgets.SDK`。覆盖天气代码、
  图标、预警解析、城市库、提醒文案、课间 / 放学判定、提供商注册、不可用状态、配置默认值。
  「在线抓取」一节需要网络，失败只打印 `FAIL`、不计入退出码，所以离线也能跑完。
- `tools/settings_harness.py`：离屏加载真实的 `SettingsPage.qml` + 真实 `Plugin` 后端（只打桩
  CW2 API），验证控件存在、Tooltip 样式、异步城市接口不阻塞、切换数据源后城市重映射、
  城市对话框、卸载时线程能收尾。
  它按 `CW2_ROOT` 环境变量、`~/Class-Widgets-2`、`D:\Huoiop 项目\CW2` 的顺序
  寻找开发环境（含 RinUI 的 venv 与 `src/qml`），换机器可用 `CW2_ROOT` 覆盖。

改动后端逻辑 → 至少跑 smoke test；改动 QML / 设置页 → 跑 settings harness；改异步路径 →
确认 GUI 线程没有新增阻塞，并检查卸载时线程能结束。

## 插件 ID 的历史差异（重要）

本仓库把插件 id 改成了 `com.helloswx.weather.huoiop`（见 `cwplugin.json`），但小组件类型 id
仍沿用上游的 `helloswx.weather`：

| 位置 | 值 |
| --- | --- |
| `cwplugin.json` `id` | `com.helloswx.weather.huoiop` |
| `main.py` `WIDGET_ID` | `helloswx.weather` |
| `qml/SettingsPage.qml` `pluginId` | `com.helloswx.weather.huoiop` |
| `qml/WidgetSettings.qml` 配置查找键 | `com.helloswx.weather.huoiop`（带旧键回退） |
| `weather/config.py` 注释里的配置键 | `com.helloswx.weather.huoiop` |
| `tools/settings_harness.py` | `com.helloswx.weather.huoiop` |

这些值对应不同的运行时概念（插件 id / 小组件 id / 配置存储键 / 测试桩），**不要无脑全局替换**：

- `SettingsPage.qml` 的 `pluginId` 必须与 `cwplugin.json` 的 `id` 完全一致——CW2 虽然会把
  `pluginId` 放进注册信息，但 RinUI 的 `safePush` 只 push 页面、不传 properties，最终是
  QML 里写死的值生效。两者不一致时 `PluginBackendBridge.get_backend()` 返回 `null`，
  设置页表现为「天气数据源列表和城市列表全空」。
- `WIDGET_ID` 是小组件类型 id，改了会让已添加到桌面的小组件找不到。保持 `helloswx.weather`，
  除非同时写迁移。
- 配置键跟着插件 id 走；升级旧 id 的安装时要考虑旧配置读取（`WidgetSettings.qml` 已做回退，
  后端配置则会在新 id 下重新初始化）。

## 提交与风格

- 注释、docstring、用户可见文案以中文为主；用户可见字符串用 `qsTr(...)` 包一层。
- 类型标注尽量完整；数据结构优先 dataclass（`weather/models.py`）或普通 dict（QML payload）。
- 捕获宽泛异常只放在线程 / 网络 / CW2 回调边界，并用 `# noqa: BLE001` 说明原因；业务代码不要
  用 `except Exception: pass` 吞错。
- `ruff check .` 保持干净。
- 提交信息用 Conventional Commits（`feat:` / `fix:` / `chore:` / `ci:` / `docs:`），
  `git-cliff` 依赖这些前缀生成 Release 说明；不符合约定的提交会被过滤掉。
- 不要提交 `dist/`、`build/`、`__pycache__/`、`*.egg-info/`、`*.cwplugin`（见 `.gitignore`）。
