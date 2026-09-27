"""Bug 修复验证脚本。

覆盖：
A. 本地意图解析单元测试（车窗升降语义、档位解析、目的地提取）
B. /route 跨城市地理编码（修复前「杭州西湖」会被解析到上海奉贤）
C. /route 相对目的地（先搜 POI 再规划）与失败用例（不再编造距离）
D. /chat 端到端回归

用法（在 car_assistant 目录下）：
    .\\venv\\Scripts\\python.exe verify_fixes.py
"""

from __future__ import annotations

from pathlib import Path

import httpx

OUT = Path("verify_report.txt")
BASE = "http://127.0.0.1:8000"
lines: list[str] = []
failures: list[str] = []


def log(text: str = "") -> None:
    lines.append(text)


def check(name: str, condition: bool, detail: str = "") -> None:
    tag = "PASS" if condition else "FAIL"
    if not condition:
        failures.append(name)
    log(f"  [{tag}] {name}" + (f"  → {detail}" if detail else ""))


# ==========================================================================
# A. 本地意图解析单元测试
# ==========================================================================
log("=" * 70)
log("A. 本地意图解析单元测试（services/deepseek.py）")
log("=" * 70)

from services.deepseek import _extract_destination, build_arguments, detect_intent  # noqa: E402

INTENT_CASES = [
    # (用户输入, 期望工具, 期望参数)
    ("把车窗升起", "set_window", {"position": "all", "state": "close"}),
    ("把左前车窗降下", "set_window", {"position": "fl", "state": "open"}),
    ("把右后车窗摇上", "set_window", {"position": "rr", "state": "close"}),
    ("打开后排加热到2档", "set_seat_heating_rear", {"level": 2}),
    ("后排加热调到3档", "set_seat_heating_rear", {"level": 3}),
    ("后排加热调到0档", "set_seat_heating_rear", {"level": 0}),
    ("关闭内饰灯", "set_interior_light", {"state": "off"}),
    ("打开内饰灯", "set_interior_light", {"state": "on"}),
    ("大灯调到远光", "set_headlight", {"state": "high"}),
    ("大灯调到近光", "set_headlight", {"state": "low"}),
    ("关闭大灯", "set_headlight", {"state": "off"}),
    # 疑问句不应被当成设置指令
    ("车窗关了吗", "get_vehicle_controls", {}),
    ("后排加热几档", "get_vehicle_controls", {}),
    ("大灯现在什么状态", "get_vehicle_controls", {}),
]

log("\n-- 意图与参数 --")
for text, want_tool, want_args in INTENT_CASES:
    got_tool = detect_intent(text)
    got_args = build_arguments(got_tool, text) if got_tool else {}
    ok = got_tool == want_tool and got_args == want_args
    check(f"{text!r}", ok, f"工具={got_tool} 参数={got_args}" + ("" if ok else f" 期望={want_tool}/{want_args}"))

log("\n-- 目的地提取（单字『去/到』只在首尾裁剪，不误伤地名） --")
DEST_CASES = [
    ("导航去成都", "成都"),
    ("带我去苏州", "苏州"),
    ("去杭州西湖", "杭州西湖"),
    ("我要去上海环球港", "上海环球港"),
    ("导航到上海虹桥火车站", "上海虹桥火车站"),
]
for text, want in DEST_CASES:
    got = _extract_destination(text)
    check(f"{text!r} → {want!r}", got == want, f"实际={got!r}")

# ==========================================================================
# B / C. 路线规划
# ==========================================================================
client = httpx.Client(timeout=90)

log("")
log("=" * 70)
log("B. /route 跨城市地理编码（核心 bug）")
log("=" * 70)
log("  修复前：「杭州西湖」→ 上海市奉贤区西湖村(52.6km)；「苏州」→ 模拟数据(5.0km)")
log("")

CITY_CASES = [
    # (目的地, 期望 distance_km 区间, 期望解析结果包含)
    ("上海虹桥火车站", (5, 40), "虹桥"),
    ("苏州", (50, 200), "苏州"),
    ("杭州西湖", (100, 300), "杭州"),
    ("北京天安门", (800, 2000), "北京"),
]

for destination, (low, high), must_contain in CITY_CASES:
    resp = client.post(f"{BASE}/route", json={"destination": destination})
    if resp.status_code != 200:
        check(f"{destination}", False, f"HTTP {resp.status_code}: {resp.text[:120]}")
        continue
    data = resp.json()
    distance = float(data.get("distance_km") or 0)
    resolved = str(data.get("destination") or "")
    ok = low <= distance <= high and must_contain in resolved and data.get("source") == "amap"
    check(
        f"{destination}",
        ok,
        f"{distance}km / {data.get('duration_min')}min / 解析为「{resolved}」/ source={data.get('source')}",
    )

log("")
log("=" * 70)
log("C. /route 相对目的地与失败用例")
log("=" * 70)

RELATIVE_CASES = ["最近的充电桩", "附近的商场", "周边的停车场"]
for destination in RELATIVE_CASES:
    resp = client.post(f"{BASE}/route", json={"destination": destination})
    if resp.status_code != 200:
        check(f"{destination}", False, f"HTTP {resp.status_code}: {resp.text[:120]}")
        continue
    data = resp.json()
    distance = float(data.get("distance_km") or 0)
    ok = data.get("source") == "amap" and 0 < distance < 20 and data.get("resolved_via") == "poi"
    check(
        f"{destination}",
        ok,
        f"终点「{data.get('destination')}」{distance}km / 解析方式={data.get('resolved_via')}",
    )

log("\n-- 无法解析的目的地应报错，而不是编造距离 --")
log("   （高德会把乱码硬凑成真实地名，例如「...不存在的地方」→「常山县地方」）")
for destination in [
    "asdkjhqwe不存在的地方",
    "不存在的地方xyz",
    "哈哈哈哈哈哈",
    "qwertyuiop",
]:
    resp = client.post(f"{BASE}/route", json={"destination": destination})
    ok = resp.status_code == 422
    detail = ""
    try:
        detail = resp.json().get("detail", "")
    except Exception:
        detail = resp.text[:120]
    check(f"{destination!r} → HTTP 422", ok, f"实际 HTTP {resp.status_code} | {detail[:90]}")

# ==========================================================================
# D. 端到端回归
# ==========================================================================
log("")
log("=" * 70)
log("D. /chat 端到端回归")
log("=" * 70)

CHAT_CASES = [
    ("我的车还有多少电？", ["get_vehicle_status"]),
    ("打开后排加热到2档", ["set_seat_heating_rear"]),
    ("把车窗升起", ["set_window"]),
    ("大灯调到远光", ["set_headlight"]),
    ("关闭内饰灯", ["set_interior_light"]),
]
for index, (message, expected_tools) in enumerate(CHAT_CASES, 1):
    resp = client.post(
        f"{BASE}/chat",
        json={"session_id": "verify-fixes", "message": message, "vehicle_id": "CAR001"},
    )
    if resp.status_code != 200:
        check(f"Q{index} {message}", False, f"HTTP {resp.status_code}")
        continue
    data = resp.json()
    tools = [t.get("tool") for t in data.get("trace", [])]
    ok = all(tool in tools for tool in expected_tools)
    check(f"Q{index} {message}", ok, f"工具={tools} engine={data.get('engine')}")
    log(f"       回复: {data.get('reply')}")

# 最终状态
log("")
log("-- 车辆控制最终状态 --")
controls = client.get(f"{BASE}/vehicle/controls").json()
log(f"  {controls}")
check("车窗全部关闭", all(v == "closed" for v in (controls.get("windows") or {}).values()),
      str(controls.get("windows")))
check("大灯=high", controls.get("headlight") == "high", str(controls.get("headlight")))
check("内饰灯=off", controls.get("interior_light") == "off", str(controls.get("interior_light")))
check("后排加热=2", controls.get("seat_heating_rear") == 2, str(controls.get("seat_heating_rear")))

# ==========================================================================
# 汇总
# ==========================================================================
log("")
log("=" * 70)
if failures:
    log(f"结果：{len(failures)} 项失败 ❌")
    for name in failures:
        log(f"  - {name}")
else:
    log("结果：全部通过 ✅")
log("=" * 70)

OUT.write_text("\n".join(lines), encoding="utf-8")
print("written:", OUT.resolve())
print("FAILURES:", len(failures))
