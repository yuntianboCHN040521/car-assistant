"""高德地图 Web 服务 API 封装。

对外提供三件事：
- ``geocode(address)``          地址 → 经纬度
- ``search_poi(...)``           以车辆为中心做周边 POI 搜索
- ``plan_route(...)``           驾车路线规划

设计原则：

1. **没有 Key 也能跑**：未配置 ``AMAP_API_KEY`` 时使用内置模拟数据（离线演示模式），
   返回结果带 ``source="mock"``，由上层明确告知用户"这是模拟数据"。
2. **绝不静默编造**：配置了 Key 却解析不出目的地时，返回 ``ok=False`` 与错误原因，
   **而不是**编一个距离糊弄过去。早先版本会硬编码 ``city="上海"``，
   导致「杭州西湖」被解析成「上海市奉贤区西湖村」，属于危险的静默错误。
3. **相对目的地先搜 POI**：「最近的充电桩」这类描述无法地理编码，
   先做 POI 搜索取最近的真实坐标，再规划路线。
"""

from __future__ import annotations

import logging
import zlib
from typing import Any

import httpx

from config import AMAP_API_KEY, DEFAULT_POI_RADIUS, HTTP_TIMEOUT

logger = logging.getLogger(__name__)

AMAP_BASE = "https://restapi.amap.com/v3"

# 上海市中心（人民广场附近），单位 (经度, 纬度) —— 注意高德用 lng,lat 顺序
SHANGHAI_CENTER: tuple[float, float] = (121.4737, 31.2304)

# 主要城市名：命中则用它缩小地理编码范围，命中不到就不限定城市（全国搜索）
_CITY_NAMES: tuple[str, ...] = (
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "重庆", "武汉",
    "西安", "天津", "长沙", "青岛", "厦门", "宁波", "无锡", "合肥", "郑州", "济南",
    "福州", "昆明", "大连", "沈阳", "哈尔滨", "东莞", "佛山", "南昌", "贵阳", "南宁",
)

# 可被当作 POI 搜索的关键词
_POI_KEYWORDS: tuple[str, ...] = (
    "充电桩", "充电站", "停车场", "加油站", "商场", "餐厅", "咖啡",
    "便利店", "超市", "洗手间", "服务区", "酒店",
)
# 出现这些词说明目的地是"附近的某类地点"，需要先搜 POI
_RELATIVE_HINTS: tuple[str, ...] = ("最近", "附近", "周边", "离我", "哪里有")

# --------------------------------------------------------------------------
# 内置模拟 POI（离线演示模式用）
# --------------------------------------------------------------------------
_MOCK_POIS: list[dict[str, Any]] = [
    {"name": "国家电网充电站(人民广场店)", "type": "充电桩", "tags": "充电桩 充电站 新能源 快充",
     "address": "黄浦区南京西路 218 号", "distance_m": 620, "lng": 121.4785, "lat": 31.2312},
    {"name": "特来电充电站(来福士广场店)", "type": "充电桩", "tags": "充电桩 充电站 新能源 快充",
     "address": "黄浦区西藏中路 268 号", "distance_m": 1100, "lng": 121.4820, "lat": 31.2330},
    {"name": "小桔充电(南京东路店)", "type": "充电桩", "tags": "充电桩 充电站 新能源",
     "address": "黄浦区南京东路 300 号", "distance_m": 1500, "lng": 121.4800, "lat": 31.2360},
    {"name": "上海第一百货商业中心停车场", "type": "停车场", "tags": "停车场 停车 车库",
     "address": "黄浦区南京东路 830 号", "distance_m": 800, "lng": 121.4760, "lat": 31.2350},
    {"name": "和平影都地下停车场", "type": "停车场", "tags": "停车场 停车 车库",
     "address": "黄浦区西藏中路 290 号", "distance_m": 950, "lng": 121.4790, "lat": 31.2320},
    {"name": "南京路步行街", "type": "商场", "tags": "商场 购物 步行街 逛街",
     "address": "黄浦区南京东路", "distance_m": 700, "lng": 121.4775, "lat": 31.2345},
    {"name": "新世界城", "type": "商场", "tags": "商场 购物 百货",
     "address": "黄浦区南京西路 2 号", "distance_m": 850, "lng": 121.4755, "lat": 31.2355},
    {"name": "中国石化加油站(成都北路站)", "type": "加油站", "tags": "加油站 加油 汽油",
     "address": "黄浦区成都北路 330 号", "distance_m": 1400, "lng": 121.4660, "lat": 31.2290},
    {"name": "星巴克(外滩中心店)", "type": "餐饮", "tags": "咖啡 餐饮 星巴克 饮品",
     "address": "黄浦区中山东一路 88 号", "distance_m": 1600, "lng": 121.4880, "lat": 31.2360},
    {"name": "麦当劳(人民广场店)", "type": "餐饮", "tags": "餐饮 快餐 汉堡 麦当劳",
     "address": "黄浦区南京西路 180 号", "distance_m": 520, "lng": 121.4710, "lat": 31.2320},
    {"name": "全家便利店(福州路店)", "type": "便利店", "tags": "便利店 超市 便利店",
     "address": "黄浦区福州路 320 号", "distance_m": 1200, "lng": 121.4790, "lat": 31.2370},
    {"name": "盒马鲜生(南京东路店)", "type": "超市", "tags": "超市 生鲜 购物",
     "address": "黄浦区南京东路 505 号", "distance_m": 1700, "lng": 121.4830, "lat": 31.2380},
]


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------
async def _amap_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    """调用高德接口并校验其业务状态码。"""
    query = {**params, "key": AMAP_API_KEY, "output": "json"}
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(f"{AMAP_BASE}/{path}", params=query)
        response.raise_for_status()
        data = response.json()
    if str(data.get("status")) != "1":
        raise RuntimeError(f"高德接口错误: {data.get('info')} ({data.get('infocode')})")
    return data


def _lnglat(value: tuple[float, float]) -> str:
    """高德要求 '经度,纬度' 且最多 6 位小数。"""
    return f"{value[0]:.6f},{value[1]:.6f}"


def _detect_city(address: str) -> str | None:
    """从地址里识别城市名；识别不到则返回 None（全国范围搜索）。"""
    for city in _CITY_NAMES:
        if city in address:
            return city
    return None


def _is_relevant_match(query: str, formatted_address: str) -> bool:
    """判断地理编码结果是否真的对应查询，过滤高德的「尽力模糊匹配」。

    高德对无意义输入也会硬凑一个结果，例如
    「asdkjhqwe不存在的地方」→「浙江省衢州市常山县地方」（当地真有个叫"地方"的村子）、
    「哈哈哈哈哈哈」→「广东省深圳市宝安区哈哈哈(劳动二队店)」。
    这类结果会给出一个看似可信但其实毫无意义的导航距离，必须挡掉。

    做法：按字符多重集计算重合度（防止「哈哈哈」重复刷分），低于阈值判为不相关。
    """
    if not formatted_address:
        return False

    query_cjk = [ch for ch in query if "\u4e00" <= ch <= "\u9fff"]
    if query_cjk:
        pool = list(formatted_address)
        matched = 0
        for char in query_cjk:
            if char in pool:
                pool.remove(char)
                matched += 1
        return matched / len(query_cjk) >= 0.6

    # 纯 ASCII 查询：要求结果里出现输入的前 3 个字符
    needle = query.strip().lower()[:3]
    return bool(needle) and needle in formatted_address.lower()


def _extract_poi_keyword(text: str) -> str | None:
    """判断目的地是不是「附近的某类地点」这类相对描述。

    命中则返回要搜索的关键词，否则返回 None 表示应按普通地址处理。
    """
    keyword = next((kw for kw in _POI_KEYWORDS if kw in text), None)
    if keyword is None:
        return None
    if any(hint in text for hint in _RELATIVE_HINTS):
        return keyword
    # 「充电桩」这种就是关键词本身，没有具体地点名
    if len(text) <= 6:
        return keyword
    return None


def _parse_amap_poi(raw: dict[str, Any]) -> dict[str, Any]:
    distance = int(float(raw.get("distance") or 0))
    lng, _, lat = (raw.get("location") or "0,0").partition(",")
    return {
        "name": raw.get("name") or "未知地点",
        "type": raw.get("type") or "",
        "address": raw.get("address") if isinstance(raw.get("address"), str) else "",
        "distance_m": distance,
        "distance_text": _format_distance(distance),
        "location": {"lng": float(lng or 0), "lat": float(lat or 0)},
    }


def _format_distance(meters: int) -> str:
    if meters <= 0:
        return "未知距离"
    if meters < 1000:
        return f"{meters} 米"
    return f"{meters / 1000:.1f} 公里"


def _summarize_steps(steps: list[dict[str, Any]], limit: int = 6) -> str:
    """把高德返回的分段导航指令压成一句话。"""
    instructions = [
        str(step.get("instruction") or "").strip()
        for step in steps
        if str(step.get("instruction") or "").strip()
    ]
    if not instructions:
        return "请按导航提示行驶。"
    text = "；".join(instructions[:limit])
    if len(instructions) > limit:
        text += "；…（后续按导航继续行驶）"
    return text


def _mock_search(keyword: str, radius: int, location: tuple[float, float], limit: int) -> list[dict[str, Any]]:
    """关键字匹配内置 POI；匹配不到时生成合成数据，避免空结果。"""
    kw = (keyword or "充电桩").strip()
    matched = [
        poi for poi in _MOCK_POIS
        if kw in poi["name"] or kw in poi["type"] or kw in poi["tags"]
    ]

    if not matched:
        seed = zlib.crc32(kw.encode("utf-8"))
        matched = [
            {
                "name": f"{kw}(模拟地点 {index})",
                "type": kw,
                "tags": kw,
                "address": f"黄浦区模拟路 {index * 12} 号",
                "distance_m": 350 * index + (seed % 200),
                "lng": round(location[0] + 0.002 * index, 6),
                "lat": round(location[1] + 0.001 * index, 6),
            }
            for index in range(1, 4)
        ]

    matched = sorted(matched, key=lambda item: item["distance_m"])
    within = [p for p in matched if p["distance_m"] <= radius] or matched
    return [
        {
            "name": poi["name"],
            "type": poi["type"],
            "address": poi["address"],
            "distance_m": poi["distance_m"],
            "distance_text": _format_distance(poi["distance_m"]),
            "location": {"lng": poi["lng"], "lat": poi["lat"]},
        }
        for poi in within[:limit]
    ]


def _mock_route(destination: str, origin: tuple[float, float]) -> dict[str, Any]:
    """确定性生成的模拟路线（同一目的地结果稳定，便于测试）。"""
    seed = zlib.crc32(destination.encode("utf-8"))
    distance_km = round(1.5 + (seed % 90) / 10, 1)          # 1.5 ~ 10.4 公里
    duration_min = max(3, round(distance_km / 0.45))         # 市区均速约 27km/h

    # 造一条弯曲的折线，让地图上看起来像条路（而非直线）
    target = (origin[0] + 0.012, origin[1] + 0.008)
    polyline = [
        [origin[1] + (target[1] - origin[1]) * i / 8 + 0.0016 * ((i % 3) - 1),
         origin[0] + (target[0] - origin[0]) * i / 8 + 0.0018 * ((i % 2) - 0.5)]
        for i in range(9)
    ]

    return {
        "ok": True,
        "source": "mock",
        "resolved_via": "mock",
        "origin": {"lng": origin[0], "lat": origin[1]},
        "target": {"lng": target[0], "lat": target[1]},
        "destination": destination,
        "distance_km": distance_km,
        "duration_min": duration_min,
        "polyline": polyline,
        "route": (
            f"【模拟路线】从当前位置出发，沿人民大道向东行驶约 400 米，"
            f"右转进入西藏中路，直行 1.2 公里后左转，"
            f"继续行驶即可到达「{destination}」，全程约 {distance_km} 公里。"
        ),
    }


async def _driving_geometry(
    origin: tuple[float, float],
    target: tuple[float, float],
    with_polyline: bool = False,
) -> dict[str, Any] | None:
    """调用高德驾车路径规划；失败返回 None。

    :param with_polyline: 是否一并返回路线折线（``extensions=all`` 时高德才会下发 polyline）。
    """
    if not AMAP_API_KEY:
        return None
    try:
        data = await _amap_get(
            "direction/driving",
            {
                "origin": _lnglat(origin),
                "destination": _lnglat(target),
                "extensions": "all" if with_polyline else "base",
                "strategy": 0,
            },
        )
    except Exception as exc:  # noqa: BLE001 —— 外部依赖
        logger.warning("驾车路径规划失败: %s", exc)
        return None

    paths = (data.get("route") or {}).get("paths") or []
    if not paths:
        return None
    path = paths[0]

    result: dict[str, Any] = {
        "distance_km": round(int(path.get("distance") or 0) / 1000, 1),
        "duration_min": max(1, round(int(path.get("duration") or 0) / 60)),
        "route": _summarize_steps(path.get("steps") or []),
    }
    if with_polyline:
        result["polyline"] = _extract_polyline(path.get("steps") or [])
    return result


def _extract_polyline(steps: list[dict[str, Any]]) -> list[list[float]]:
    """把高德各段 step 的 polyline 拼成一条完整折线。

    高德的 polyline 是 ``"lng,lat;lng,lat;..."`` 字符串；
    对外统一转成 ``[[lat, lng], ...]``（Leaflet 用 lat,lng 顺序）。
    """
    points: list[list[float]] = []
    for step in steps:
        raw = step.get("polyline")
        if not isinstance(raw, str) or not raw:
            continue
        for pair in raw.split(";"):
            lng, _, lat = pair.partition(",")
            try:
                points.append([float(lat), float(lng)])
            except ValueError:
                continue
    # 抽稀：折线点可能上千个，前端画图用不到这么密
    if len(points) > 600:
        stride = max(1, len(points) // 600)
        points = points[::stride] + [points[-1]]
    return points


# --------------------------------------------------------------------------
# 沿途搜索
# --------------------------------------------------------------------------
def _sample_along(polyline: list[list[float]], count: int) -> list[tuple[float, float]]:
    """在折线上等距取 count 个采样点，返回 (经度, 纬度) 列表。"""
    if not polyline:
        return []
    if len(polyline) <= count:
        return [(point[1], point[0]) for point in polyline]

    step = (len(polyline) - 1) / (count - 1)
    indices = sorted({round(i * step) for i in range(count)})
    return [(polyline[i][1], polyline[i][0]) for i in indices]


async def search_along_route(
    destination: str,
    keyword: str,
    origin: tuple[float, float] | None = None,
    max_stops: int = 6,
    radius: int = 8000,
) -> dict[str, Any]:
    """沿途搜索：先规划路线，再沿折线采样、分别搜 POI，最后合并去重。

    这是补上"长途出行"能力缺口的关键接口 —— 之前只能搜车辆当前位置周边。

    :param max_stops: 沿路最多采样几个点去搜。
    :param radius: 每个采样点的搜索半径（米）。
    """
    start = origin or SHANGHAI_CENTER
    destination = (destination or "").strip()
    keyword = (keyword or "").strip()
    if not destination or not keyword:
        return {"ok": False, "error": "沿途搜索需要同时提供目的地和搜索关键词"}

    # 1) 解析目的地
    target: tuple[float, float] | None = None
    label = destination
    poi_keyword = _extract_poi_keyword(destination)
    if poi_keyword:
        poi_result = await search_poi(poi_keyword, location=start, limit=1)
        pois = poi_result.get("pois") or []
        if pois:
            target = (pois[0]["location"]["lng"], pois[0]["location"]["lat"])
            label = pois[0]["name"]
    if target is None:
        geo = await geocode(destination)
        if geo:
            target = (geo["lng"], geo["lat"])
            label = geo.get("formatted_address") or destination
    if target is None:
        if not AMAP_API_KEY:
            return {
                "ok": True,
                "source": "mock",
                "destination": destination,
                "keyword": keyword,
                "pois": [],
                "message": f"离线模式下无法做沿途搜索（{destination}）",
            }
        return {
            "ok": False,
            "destination": destination,
            "error": f"无法解析目的地「{destination}」，请提供更具体的地址。",
        }

    # 2) 路线 + 折线
    geometry = await _driving_geometry(start, target, with_polyline=True)
    if geometry is None or not geometry.get("polyline"):
        return {
            "ok": False,
            "destination": label,
            "error": f"暂时拿不到前往「{label}」的路线，无法做沿途搜索。",
        }

    polyline: list[list[float]] = geometry["polyline"]

    # 3) 沿折线采样并逐点搜索
    samples = _sample_along(polyline, max_stops + 2)  # 去掉首尾（起点附近/终点）
    samples = samples[1:-1][:max_stops] if len(samples) > 2 else samples

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    sources: set[str] = set()

    for index, point in enumerate(samples, 1):
        result = await search_poi(keyword, radius=radius, location=point, limit=3)
        sources.add(str(result.get("source")))
        for poi in result.get("pois") or []:
            name = str(poi.get("name") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            merged.append({**poi, "near_stop": index})
        if len(merged) >= max_stops:
            break

    distance_km = geometry.get("distance_km")
    duration_min = geometry.get("duration_min")

    if not merged:
        return {
            "ok": False,
            "destination": label,
            "keyword": keyword,
            "distance_km": distance_km,
            "error": f"沿「{start}→{label}」这条路线，沿途没有搜到「{keyword}」。",
        }

    return {
        "ok": True,
        "source": "mock" if sources == {"mock"} else "amap",
        "destination": label,
        "keyword": keyword,
        "distance_km": distance_km,
        "duration_min": duration_min,
        "sampled_stops": len(samples),
        "pois": merged[:max_stops],
        "polyline": polyline,
        "origin": {"lng": start[0], "lat": start[1]},
        "target": {"lng": target[0], "lat": target[1]},
    }


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------
async def geocode(address: str) -> dict[str, Any] | None:
    """地址 → 经纬度。

    不再硬编码城市：地址里出现已知城市名时用它缩小范围，否则全国搜索。
    没有 Key 或解析失败时返回 None。
    """
    if not AMAP_API_KEY or not address.strip():
        return None

    params: dict[str, Any] = {"address": address.strip()}
    city = _detect_city(address)
    if city:
        params["city"] = city

    try:
        data = await _amap_get("geocode/geo", params)
    except Exception as exc:  # noqa: BLE001 —— 外部依赖，失败即降级
        logger.warning("地理编码失败（%s）: %s", address, exc)
        return None

    geocodes = data.get("geocodes") or []
    if not geocodes:
        logger.info("地理编码无结果: %s", address)
        return None

    first = geocodes[0]
    formatted = first.get("formatted_address") or address

    # 挡掉高德的模糊误匹配
    if not _is_relevant_match(address, formatted):
        logger.info("地理编码结果与查询不相关，判为无法解析: %s -> %s", address, formatted)
        return None

    lng, _, lat = (first.get("location") or "0,0").partition(",")
    return {
        "lng": float(lng or 0),
        "lat": float(lat or 0),
        "city": first.get("city") if isinstance(first.get("city"), str) else "",
        "formatted_address": formatted,
    }


async def search_poi(
    keyword: str,
    radius: int = DEFAULT_POI_RADIUS,
    location: tuple[float, float] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """周边 POI 搜索。``location`` 为 (经度, 纬度)，默认上海市中心。"""
    origin = location or SHANGHAI_CENTER
    resolved_radius = int(radius or DEFAULT_POI_RADIUS)

    if AMAP_API_KEY:
        try:
            data = await _amap_get(
                "place/around",
                {
                    "location": _lnglat(origin),
                    "keywords": keyword,
                    "radius": resolved_radius,
                    "offset": min(limit, 20),
                    "page": 1,
                    "sortrule": "distance",
                    "extensions": "base",
                },
            )
            pois = [_parse_amap_poi(item) for item in (data.get("pois") or [])][:limit]
            if pois:
                return {
                    "ok": True,
                    "source": "amap",
                    "keyword": keyword,
                    "radius": resolved_radius,
                    "origin": {"lng": origin[0], "lat": origin[1]},
                    "pois": pois,
                }
            logger.info("高德返回空 POI 结果: %s", keyword)
        except Exception as exc:  # noqa: BLE001
            logger.warning("POI 搜索失败（%s）: %s", keyword, exc)

        # 配了 Key 却搜不到，如实告知，不编造
        return {
            "ok": False,
            "source": "amap",
            "keyword": keyword,
            "origin": {"lng": origin[0], "lat": origin[1]},
            "pois": [],
            "error": f"附近 {resolved_radius} 米内没有找到「{keyword}」，可以换个关键词或扩大范围。",
        }

    # 离线演示模式
    return {
        "ok": True,
        "source": "mock",
        "keyword": keyword,
        "radius": resolved_radius,
        "origin": {"lng": origin[0], "lat": origin[1]},
        "pois": _mock_search(keyword, resolved_radius, origin, limit),
    }


async def plan_route(
    destination: str,
    origin: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """驾车路线规划。

    解析顺序：
    1. 「附近的充电桩」这类相对描述 → 先搜 POI，取最近结果作为终点
    2. 普通地址 → 地理编码
    3. 两者都失败且配置了 Key → 返回 ``ok=False`` 并说明原因（**不编造距离**）
    4. 未配置 Key → 离线模拟数据，``source="mock"``
    """
    start = origin or SHANGHAI_CENTER
    destination = (destination or "").strip() or "最近的充电站"

    target: tuple[float, float] | None = None
    label = destination
    resolved_via: str | None = None

    # 1) 相对描述 → 先搜 POI
    poi_keyword = _extract_poi_keyword(destination)
    if poi_keyword:
        poi_result = await search_poi(poi_keyword, location=start, limit=1)
        pois = poi_result.get("pois") or []
        if pois:
            target = (pois[0]["location"]["lng"], pois[0]["location"]["lat"])
            label = pois[0]["name"]
            resolved_via = "poi"

    # 2) 普通地址 → 地理编码
    if target is None:
        geo = await geocode(destination)
        if geo:
            target = (geo["lng"], geo["lat"])
            label = geo.get("formatted_address") or destination
            resolved_via = "geocode"

    # 3) 没解析出目的地
    if target is None:
        if not AMAP_API_KEY:
            return _mock_route(destination, start)
        return {
            "ok": False,
            "source": "unresolved",
            "destination": destination,
            "error": (
                f"无法解析目的地「{destination}」。"
                f"请提供更具体的地址，例如「上海虹桥火车站」或「杭州西湖」。"
            ),
        }

    # 4) 真实路径规划（带折线，供地图绘制）
    geometry = await _driving_geometry(start, target, with_polyline=True)
    if geometry is None:
        return {
            "ok": False,
            "source": "amap-error",
            "destination": label,
            "error": f"路线规划服务暂时不可用，无法生成前往「{label}」的路线，请稍后再试。",
        }

    return {
        "ok": True,
        "source": "amap",
        "resolved_via": resolved_via,
        "origin": {"lng": start[0], "lat": start[1]},
        "target": {"lng": target[0], "lat": target[1]},
        "destination": label,
        **geometry,
    }
