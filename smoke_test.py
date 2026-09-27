"""车辆控制功能验证脚本：结果写入 UTF-8 文件，规避控制台编码问题。"""

from pathlib import Path

import httpx

OUT = Path("smoke_report.txt")
BASE = "http://127.0.0.1:8000"
lines: list[str] = []


def log(text: str = "") -> None:
    lines.append(text)


client = httpx.Client(timeout=120)

# ---------- 0. 重置到默认值 ----------
log("== 0. 重置 CAR001 到默认状态 ==")
for item, value in [
    ("seat_heating_rear", 0),
    ("window_fl", "close"),
    ("window_fr", "close"),
    ("window_rl", "close"),
    ("window_rr", "close"),
    ("headlight", "auto"),
    ("interior_light", "off"),
]:
    resp = client.post(f"{BASE}/vehicle/controls", json={"item": item, "value": value})
    log(f"  重置 {item:18s} -> HTTP {resp.status_code}")

# ---------- 1. GET /vehicle/controls ----------
log("")
log("== 1. GET /vehicle/controls ==")
data = client.get(f"{BASE}/vehicle/controls").json()
log(f"  {data}")

# ---------- 2. POST /vehicle/controls 手动设置 ----------
log("")
log("== 2. POST /vehicle/controls 手动设置 ==")
cases = [
    ("seat_heating_rear", 3),
    ("window_rl", "open"),
    ("headlight", "low"),
    ("interior_light", "on"),
]
for item, value in cases:
    resp = client.post(f"{BASE}/vehicle/controls", json={"item": item, "value": value})
    body = resp.json()
    log(f"  {item:18s} = {str(value):6s} -> HTTP {resp.status_code} | {body.get('message')}")

log("  最终状态: " + str(client.get(f"{BASE}/vehicle/controls").json()))

# ---------- 3. 非法参数应被拒绝 ----------
log("")
log("== 3. 非法参数校验 ==")
for payload in [
    {"item": "seat_heating_rear", "value": 9},
    {"item": "headlight", "value": "blink"},
    {"item": "window_fl", "value": "shatter"},
    {"item": "unknown_item", "value": 1},
]:
    resp = client.post(f"{BASE}/vehicle/controls", json=payload)
    log(f"  {payload} -> HTTP {resp.status_code} | {resp.json().get('detail')}")

# ---------- 4. 对话触发工具 ----------
log("")
log("== 4. 对话触发车辆控制工具 ==")
SESSION = "ctrl-test"
conversations = [
    "打开后排加热到2档",
    "把左前车窗打开",
    "大灯调到远光",
    "关闭内饰灯",
    "现在车窗都关了吗？",
]
for index, message in enumerate(conversations, 1):
    resp = client.post(
        f"{BASE}/chat",
        json={"session_id": SESSION, "message": message, "vehicle_id": "CAR001"},
    )
    body = resp.json()
    tools = body.get("trace", [])
    log(f"  Q{index}: {message}")
    log(f"      HTTP {resp.status_code} | engine={body.get('engine')}")
    for trace in tools:
        log(f"      工具: {trace.get('tool')}  参数: {trace.get('arguments')}")
        result = trace.get("result", {})
        if "message" in result:
            log(f"      结果: {result.get('message')}")
            log(f"      状态: {result.get('controls', {}).get('seat_heating_rear')}档 / "
                f"{result.get('controls', {}).get('windows')} / "
                f"{result.get('controls', {}).get('headlight')} / "
                f"{result.get('controls', {}).get('interior_light')}")
    log(f"      回复: {body.get('reply')}")
    log("")

# ---------- 5. 最终数据库状态 + 断言 ----------
log("== 5. 最终控制状态与断言 ==")
final = client.get(f"{BASE}/vehicle/controls").json()
log(f"  实际状态: {final}")

expected = {
    "seat_heating_rear": 2,          # 由「打开后排加热到2档」设置
    "window_fl": "open",             # 由「把左前车窗打开」设置
    "window_rl": "open",             # 由第 2 节手动设置
    "window_fr": "closed",
    "window_rr": "closed",
    "headlight": "high",             # 由「大灯调到远光」设置
    "interior_light": "off",         # 由「关闭内饰灯」设置
}
actual = {
    "seat_heating_rear": final.get("seat_heating_rear"),
    "window_fl": (final.get("windows") or {}).get("fl"),
    "window_rl": (final.get("windows") or {}).get("rl"),
    "window_fr": (final.get("windows") or {}).get("fr"),
    "window_rr": (final.get("windows") or {}).get("rr"),
    "headlight": final.get("headlight"),
    "interior_light": final.get("interior_light"),
}

log("")
all_pass = True
for key, want in expected.items():
    got = actual.get(key)
    ok = got == want
    all_pass = all_pass and ok
    log(f"  [{'PASS' if ok else 'FAIL'}] {key:18s} 期望={want!r:10s} 实际={got!r}")

log("")
log("  总体结果: " + ("全部通过 ✅" if all_pass else "存在失败 ❌"))

OUT.write_text("\n".join(lines), encoding="utf-8")
print("written:", OUT.resolve())
