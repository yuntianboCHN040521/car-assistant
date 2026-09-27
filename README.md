# 智能座舱助手（Web 模拟版）

在浏览器里模拟车载语音助手：支持**多轮对话**、**车辆状态查询**与**地图路线规划**。
后端用 FastAPI + SQLite，对话理解走 DeepSeek Function Calling，地图能力走高德 Web API，
前端是单文件 HTML + Web Speech API 语音输入。

> **零配置可跑**：没配 `DEEPSEEK_API_KEY` 会自动降级为本地规则引擎，没配 `AMAP_API_KEY`
> 会使用内置模拟 POI / 路线数据。两条降级路径让项目在任何机器上都能完整演示。

---

## 技术栈

| 层次 | 选型 |
|---|---|
| 后端 | Python 3.11 + FastAPI + Uvicorn |
| 数据库 | SQLite + SQLAlchemy 2.x |
| 对话理解 | DeepSeek API（`deepseek-chat`）+ Function Calling |
| 地图服务 | 高德地图 Web 服务 API（POI 搜索 + 驾车路线规划） |
| 前端 | 原生 HTML + JS，Web Speech API 做语音输入，SpeechSynthesis 做语音播报 |

---

## 快速开始

```bash
cd car_assistant
pip install -r requirements.txt

# 初始化数据库（建表 + 写入 3 辆上海模拟车辆）
python init_db.py

# 启动服务
uvicorn main:app --reload --port 8000
```

打开浏览器访问 **<http://127.0.0.1:8000>**，交互式 API 文档在 `/docs`。

### 配置 API Key（可选）

```bash
cp .env.example .env   # Windows: copy .env.example .env
```

```dotenv
DEEPSEEK_API_KEY=sk-xxxxxxxx
AMAP_API_KEY=xxxxxxxxxxxxxxxx
```

| 环境变量 | 作用 | 不配置的后果 |
|---|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek 对话 + 工具调用 | 降级为本地规则引擎（关键词意图识别） |
| `AMAP_API_KEY` | 高德 POI 搜索 / 路线规划 | 使用内置模拟数据 |
| `DEFAULT_VEHICLE_ID` | 默认车辆编号 | 默认 `CAR001` |
| `HISTORY_LIMIT` | 送入模型的历史消息条数 | 默认 `10` |
| `MAX_TOOL_ROUNDS` | 单轮最多工具调用轮次 | 默认 `4` |
| `DEFAULT_POI_RADIUS` | POI 默认搜索半径（米） | 默认 `3000` |

---

## 项目结构

```
car_assistant/
├── main.py                  # FastAPI 入口 + 静态页面挂载
├── config.py                # 环境变量集中读取
├── database.py              # SQLite 连接与会话管理
├── models.py                # SQLAlchemy 模型
├── init_db.py               # 初始化数据库 + 插入模拟数据
├── requirements.txt
├── .env.example
├── routers/
│   ├── chat.py              # POST /chat（对话主入口）
│   ├── vehicle.py           # GET /vehicle/status
│   ├── controls.py          # GET/POST /vehicle/controls（车辆控制）
│   ├── route.py             # POST /route
│   └── preferences.py       # 用户偏好读写（user_preferences 表）
├── services/
│   ├── deepseek.py          # DeepSeek API 封装 + Function Calling 循环
│   ├── amap.py              # 高德地图 API 封装（含降级）
│   ├── controls.py          # 车辆控制业务逻辑（校验 + 落库）
│   └── vehicles.py          # 车辆/偏好数据访问辅助
└── static/
    └── index.html           # 前端单页（语音输入 + 车辆控制面板）
```

> 相比原始设计，额外增加了 `config.py`（集中配置）、`services/vehicles.py`（复用查询）、
> `services/controls.py`（REST 与工具调用共用同一套控制逻辑）和 `routers/preferences.py`
> （让 `user_preferences` 表真正被使用）。

---

## 数据库设计（SQLite）

### vehicle_status

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER | 主键 |
| vehicle_id | TEXT | 车辆编号（唯一） |
| battery_percent | INTEGER | 电量百分比 |
| range_km | INTEGER | 剩余续航（公里） |
| location_lat | REAL | 当前纬度 |
| location_lng | REAL | 当前经度 |
| tire_pressure | TEXT | 胎压（JSON 字符串） |
| updated_at | TIMESTAMP | 更新时间 |

### chat_history

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER | 主键 |
| session_id | TEXT | 会话 ID（索引） |
| role | TEXT | user / assistant |
| content | TEXT | 消息内容 |
| created_at | TIMESTAMP | 创建时间 |

### user_preferences

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER | 主键 |
| user_id | TEXT | 用户 ID（索引） |
| key | TEXT | 偏好项 |
| value | TEXT | 偏好值 |

### vehicle_controls

车辆控制状态（**全部为模拟数据，不对应任何真实硬件**）。

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER | 主键 |
| vehicle_id | TEXT | 车辆编号（唯一） |
| seat_heating_rear | INTEGER | 后排座椅加热档位，0~3（0=关闭） |
| window_fl | TEXT | 左前车窗：open / closed / partial |
| window_fr | TEXT | 右前车窗：open / closed / partial |
| window_rl | TEXT | 左后车窗：open / closed / partial |
| window_rr | TEXT | 右后车窗：open / closed / partial |
| headlight | TEXT | 大灯：off / low / high / auto |
| interior_light | TEXT | 内饰灯：off / on |
| updated_at | TIMESTAMP | 更新时间 |

默认值：后排加热 `0` 档、车窗全 `closed`、大灯 `auto`、内饰灯 `off`。

**模拟数据**：`CAR001 / CAR002 / CAR003` 三辆车，均位于上海市中心（约 31.23, 121.47）附近。

---

## API 接口

### `POST /chat` — 对话主入口

```json
// 请求
{ "session_id": "abc123", "message": "我的车还有多少电？" }
```

```json
// 响应
{
  "reply": "您的车当前电量为 78%，剩余续航约 320 公里。四轮胎压都在正常范围内。",
  "session_id": "abc123",
  "engine": "deepseek",
  "trace": [
    { "tool": "get_vehicle_status", "arguments": {}, "result": { "battery_percent": 78, "...": "..." } }
  ]
}
```

`engine` 为 `deepseek`（真实大模型）或 `local`（本地规则引擎）；
`trace` 是本轮的工具调用轨迹，前端会渲染成可展开的调试面板。

### `GET /vehicle/status` — 车辆实时状态

```json
{
  "vehicle_id": "CAR001",
  "battery_percent": 78,
  "range_km": 320,
  "location": { "lat": 31.2304, "lng": 121.4737 },
  "tire_pressure": { "fl": 2.4, "fr": 2.4, "rl": 2.5, "rr": 2.5 },
  "updated_at": "2025-01-01T00:00:00"
}
```

查询参数 `?vehicle_id=CAR002` 可切换车辆。

### `POST /route` — 路线规划（不经大模型，低延迟）

```json
// 请求
{ "destination": "最近的充电桩" }
```

```json
// 响应
{
  "destination": "最近的充电桩",
  "distance_km": 2.3,
  "duration_min": 8,
  "route": "从当前位置出发，沿人民大道向东行驶…",
  "source": "mock"
}
```

### `GET /vehicle/controls` — 读取车辆控制状态

```json
{
  "vehicle_id": "CAR001",
  "seat_heating_rear": 2,
  "windows": { "fl": "open", "fr": "closed", "rl": "open", "rr": "closed" },
  "headlight": "high",
  "interior_light": "off",
  "updated_at": "2025-01-01T00:00:00"
}
```

### `POST /vehicle/controls` — 手动设置某个控制项

```json
// 请求
{ "item": "headlight", "value": "high" }
```

```json
// 响应
{
  "ok": true,
  "message": "大灯已切换为远光灯",
  "controls": { "seat_heating_rear": 2, "windows": { "...": "..." }, "headlight": "high", "interior_light": "off" }
}
```

`item` 可取：`seat_heating_rear`、`window_fl`、`window_fr`、`window_rl`、`window_rr`、
`headlight`、`interior_light`。

参数非法返回 **400** 并附带具体原因，例如：

```json
{ "detail": "后排加热档位必须在 0~3 之间，收到：9" }
```

### 其它辅助接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/vehicle/list` | 列出全部模拟车辆 |
| POST | `/vehicle/simulate` | 模拟电量变化（演示用） |
| GET | `/chat/history` | 读取会话历史 |
| DELETE | `/chat/history` | 清空会话历史 |
| GET / PUT | `/preferences` | 读取 / 更新用户偏好 |
| GET | `/health` | 健康检查，返回当前引擎与地图来源 |

---

## 核心逻辑

```
用户发消息
   │
   ├─ 1. 存入 chat_history
   │
   ├─ 2. 取最近 10 条历史 → 拼成 messages（system + 历史 + 本轮）
   │      system 中注入车辆档案与用户偏好
   │
   ├─ 3. 发给 DeepSeek，由 Function Calling 判断意图
   │      ├─ 闲聊        → 直接回复
   │      ├─ 查车辆状态  → get_vehicle_status()  → 查 SQLite
   │      ├─ 找地点      → search_poi(keyword, radius) → 调高德 API
   │      └─ 规划路线    → plan_route(destination)     → 调高德 API
   │
   ├─ 4. 工具结果回灌模型 → 生成自然语言回复（最多 4 轮）
   │
   └─ 5. 助手回复存入 chat_history → 返回前端
```

### Function Calling 工具定义

| 工具 | 描述 | 参数 |
|---|---|---|
| `get_vehicle_status` | 获取当前车辆的实时状态 | 无 |
| `search_poi` | 搜索附近的兴趣点 | `keyword` (string)、`radius` (integer) |
| `plan_route` | 规划到目的地的路线 | `destination` (string) |
| `get_vehicle_controls` | 查询全部控制状态 | 无 |
| `set_seat_heating_rear` | 设置后排加热档位 | `level` (int, 0~3) |
| `set_window` | 控制车窗开闭 | `position` (fl/fr/rl/rr/all)、`state` (open/close) |
| `set_headlight` | 控制大灯 | `state` (off/low/high/auto) |
| `set_interior_light` | 控制内饰灯 | `state` (on/off) |

### 防「静默错误」的三道保险

实测发现 DeepSeek 在 `tool_choice="auto"` 下**偶发地会跳过工具调用**：

- 对「大灯调到远光」直接回一句"已为您执行"，而数据库状态没变；
- 对「我的车还有多少电」直接报一个数字，而没查数据库。

两者都是**静默错误**——用户以为成功了，实际什么都没发生。为此做了三层处理：

1. **实时数据不进提示词**：`routers/chat.py` 的 `_build_system_prompt` 只注入车辆编号与位置，
   **故意不注入电量/续航/胎压**，让模型无法照抄、必须调用 `get_vehicle_status`。
2. **首轮强制指定函数**：本地意图解析已确定用户要调用哪个工具时，首轮请求带
   `tool_choice={"type":"function","function":{"name":...}}`，逼模型真正发起 Function Calling
   （服务端不接受该写法时自动回退 `auto`）。
3. **安全网兜底**：若模型最终仍没调用对应工具，代码**代为真正执行/查询一次**，
   再基于真实结果重写回复，并把 `engine` 标记为 `deepseek+guard`。

前端可用 `engine` 字段区分：`deepseek`（模型正常调用）、
`deepseek+guard`（触发了兜底）、`local`（未配置 Key，本地规则引擎）。

### 路线规划：绝不编造距离

早先版本 `geocode()` 里硬编码了 `city="上海"`，导致：

| 输入 | 修复前 | 修复后 |
|---|---|---|
| 杭州西湖 | 上海市奉贤区西湖村，52.6 km ❌ | 浙江省杭州市西湖区，183.0 km ✅ |
| 苏州 | 降级成模拟数据，5.0 km ❌ | 江苏省苏州市，100.6 km ✅ |
| 北京天安门 | — | 北京市东城区天安门，1230.3 km ✅ |

现在的解析顺序：

1. **相对描述**（"最近的充电桩""附近的商场"）→ 先搜 POI 取最近的真实坐标，再规划路线
2. **普通地址** → 地理编码（地址里含已知城市名时用它缩小范围，否则全国搜索）
3. **解析失败** → 返回 `ok=false` 与原因，HTTP **422**，**不再编造距离**
4. **未配置 Key** → 离线模拟数据，`source="mock"`，回复里明确标注"离线模拟数据"

另外高德地理编码会**"尽力"模糊匹配**——`asdkjhqwe不存在的地方` 会被它匹配到
「浙江省衢州市常山县**地方**」（当地真有个叫"地方"的村子），
`哈哈哈哈哈哈` 会被匹配到「深圳市宝安区哈哈哈(劳动二队店)」。
这类结果会给出看似可信但毫无意义的导航距离，因此加了 `_is_relevant_match()`
按字符多重集重合度把关（阈值 0.6），不达标一律判为无法解析。

### 降级策略

| 触发条件 | 行为 |
|---|---|
| 未配置 `DEEPSEEK_API_KEY` | 本地规则引擎：关键词识别意图 → 调同一批工具 → 模板拼装回复 |
| DeepSeek 调用报错 / 超时 | 同上，并在回复末尾标注降级原因 |
| 单个工具执行异常 | 捕获后把 `{"error": ...}` 回灌模型，不中断整轮对话 |
| 未配置 `AMAP_API_KEY` | 使用内置 12 条上海 POI 与确定性生成的模拟路线 |
| 高德接口报错 / 无结果 | 同上，返回结果带 `source: "mock"` 标记 |

---

## 前端功能

界面为三栏布局：**左＝数据 · 中＝车辆可视化 · 右＝对话**。

### 车辆可视化（中间栏）

两张示意图**左右并排**，纵向仅占约 530px，在 1366×768 及以上的屏幕可以**一屏完整看到，不需要滚动**。

控制面板收进右侧的**滑出式抽屉**，由中间栏顶部的「🎛 车辆控制面板」按钮打开：

- 宽屏下抽屉会为对话区让出空间（`.app.controls-open` 增加 `padding-right`），
  所以**车图、控件、对话三者在同一屏内都能看到**，调整时能立刻看到车图反应
- 按 `Esc`、点 ✕、或再次点顶部按钮均可关闭
- 窄屏（≤1180px）下退化为覆盖式抽屉

控制面板的每一次改动（无论是点击，还是对话 / 语音触发）都会实时反映到两张示意图上。

**① 车辆外观 · 俯视拆解图**

| 控件 | 视觉反馈 |
|---|---|
| 大灯 off | 灯罩暗灰，无光束 |
| 大灯 auto | 灯罩青色发光（待命状态） |
| 大灯 low | 灯罩转为黄色 + 两束近光光锥 |
| 大灯 high | 亮白灯罩 + 近光光锥加长一倍，尾灯同步点亮 |
| 车窗 open / partial | 对应车窗转为青色发光 / 琥珀色 |
| 内饰灯 on | 座舱中心发出暖黄光晕 |
| 后排加热 1~3 档 | 后排区域转为橙→红渐变发光，档位越高越亮，并缓慢脉动 |

**② 车内视角图**

座舱正视示意，包含前挡风玻璃、A 柱、仪表台、仪表盘、中控屏、出风口、
方向盘、两个前排座椅（含头枕）与后排座椅。

- **方向盘中心刻意不设任何品牌标识**，只有纯几何圆环与辐条（`wheel-hub`）
- **后排座椅加热开启时**，后排座椅上方浮出一个橙红色「加热」图标
  （方块 + 座椅轮廓 + 动态热气波纹），暖色随档位从琥珀→橙→红递进；
  同时后排座椅本体会发出橙色光晕
- 内饰灯打开时，整个座舱泛起暖黄氛围光

两张图下方各有状态标签行（如「大灯 远光」「车窗 2 扇开启」「后排加热 3 档」），
方便一眼确认当前状态。

### 其它

- **车辆仪表盘**（左栏）：电量环、剩余续航、四轮胎压（异常自动标红）、当前经纬度
- **多车切换**：下拉框切 `CAR001~003`，状态实时刷新
- **语音输入**：点击 🎤 调用 Web Speech API（`zh-CN`），识别完成自动发送
- **语音播报**：可开关，助手回复用 `SpeechSynthesis` 朗读
- **工具调用可视化**：每条回复下方显示 `tool()` 调用轨迹，可展开看原始 JSON
- **快捷指令**：5 个预设问题一键发送
- **演示工具**：「行驶 15%」「充满」按钮直接改动电量，方便演示状态查询

> 语音输入依赖 Web Speech API，请使用 **Chrome / Edge**，并允许麦克风权限。
> 若浏览器不支持，按钮会自动禁用并给出提示。

---

## 冒烟测试

```bash
# 健康检查
curl http://127.0.0.1:8000/health

# 车辆状态
curl http://127.0.0.1:8000/vehicle/status

# 对话
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id":"t1","message":"我的车还有多少电？"}'

# 路线规划
curl -X POST http://127.0.0.1:8000/route \
  -H "Content-Type: application/json" \
  -d '{"destination":"上海虹桥火车站"}'
```

---

## 说明与边界

- 本项目是**教学 / 演示用的模拟版**，车辆数据全部为写死的模拟数据，未连接任何真实车机。
- `location_lat` / `location_lng` 与高德的 `lng,lat` 顺序相反，代码中已在调用处显式转换。
- 高德 Web 服务 Key 需要在[高德开放平台](https://lbs.amap.com/)申请，并选择「Web 服务」类型。
- 对话历史按 `session_id` 隔离，刷新页面会生成新会话；历史记录保存在 SQLite 中。
# car-assistant
