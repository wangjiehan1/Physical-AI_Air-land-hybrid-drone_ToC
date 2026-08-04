# MaixCAM2 陆空视觉跟随前端与飞控接口设计 V1

## 1. 总体结构

网页控制端使用 `:8080`，MJPEG 图传继续使用 `:8000/stream`。

```text
浏览器
  ├── GET /api/v1/state
  ├── PATCH /api/v1/follow/config
  ├── POST /api/v1/domain
  ├── POST /api/v1/follow/start
  ├── POST /api/v1/follow/hold
  └── POST /api/v1/control/heartbeat

HTTP线程
  └── 只修改期望状态，不直接调用PX4

FollowManager
  ├── 陆空切换
  ├── 起飞/降落
  ├── Offboard预发送
  ├── Follow/Hold
  └── 错误状态机

控制线程
  ├── Rover vx/vy
  ├── Quad vx/vy/vz/yaw_rate
  └── Gimbal v2 Pitch
```

HTTP 线程不能等待起飞、降落和形态切换完成；这些操作必须提交给异步状态机。

## 2. 三种跟随模式

### Ground Follow

```text
shape = Rover
SET_POSITION_TARGET_LOCAL_NED
有效字段 = vx, vy
```

视觉业务层计算：

```text
人物纵向目标点误差 → speed
人物横向目标点误差 → yaw-rate request
yaw-rate request → bearing offset → NED vx/vy
```

HOLD 时持续发送：

```text
vx=0
vy=0
```

### Air / Gimbal Level

前端显示“镜头水平”。

```text
云台 Pitch 固定水平
人物横向误差 → Quad yaw_rate
人物纵向误差 → Quad vz
人物框高度误差 → Quad vx
```

高度滑条禁用。飞行器通过升降让人物回到设定画面点。

### Air / Fixed Altitude

前端显示“定高跟随”。

```text
高度滑条 → local NED z target
人物横向误差 → Quad yaw_rate
人物框高度误差 → Quad水平速度
人物纵向误差 → 云台Pitch
```

飞行器保持高度，摄像头通过俯仰把人物保持在目标画面点。

## 3. HOLD 语义

HOLD 只停止车辆移动，不关闭识别。

```text
Ground:
  vx=0, vy=0

Air / Gimbal Level:
  vx=0, vy=0, vz=0, yaw_rate=0
  云台保持水平

Air / Fixed Altitude:
  水平速度=0
  yaw_rate=0
  继续保持height_m
  云台可以继续跟踪人物
```

HOLD 不在空中直接 Disarm。

## 4. 必须区分期望状态和实际状态

不要只使用一个 `domain` 字段。

```text
desired_domain = 用户选择的 ground/air
actual_shape   = EXTENDED_SYS_STATE 的 Rover/Quad
operation      = 当前正在切换、起飞还是降落
```

例如用户点 Air 后：

```json
{
  "desired_domain": "air",
  "actual_shape": "rover",
  "operation": {
    "type": "transition_to_air",
    "stage": "switching_to_quad"
  }
}
```

只有完成起飞后才进入：

```json
{
  "desired_domain": "air",
  "actual_shape": "quad",
  "operation": {
    "type": "none",
    "stage": "ready"
  }
}
```

## 5. API

### GET /api/v1/capabilities

```json
{
  "domains": ["ground", "air"],
  "air_modes": ["gimbal_level", "fixed_altitude"],
  "height": {
    "min_m": 0.5,
    "max_m": 5.0,
    "step_m": 0.1
  },
  "target_point": {
    "min": 0.0,
    "max": 1.0
  },
  "stream_port": 8000,
  "control_port": 8080,
  "lease_timeout_ms": 2000
}
```

### GET /api/v1/state

```json
{
  "revision": 381,
  "control": {
    "desired_domain": "air",
    "air_mode": "fixed_altitude",
    "follow_state": "hold",
    "height_m": 2.5,
    "target_point": {
      "x": 0.50,
      "y": 0.55
    },
    "link_watchdog_ms": 1470
  },
  "operation": {
    "type": "none",
    "stage": "ready",
    "progress": 1.0,
    "message": "",
    "error_code": null
  },
  "vehicle": {
    "connected": true,
    "actual_shape": "quad",
    "armed": true,
    "landed": false,
    "flight_mode": "OFFBOARD",
    "height_m": 2.46,
    "battery_percent": 72
  },
  "tracking": {
    "present": true,
    "target_id": 1,
    "confidence": 0.84,
    "state": "tracking",
    "center": {
      "x": 0.48,
      "y": 0.61
    },
    "error": {
      "x": -0.02,
      "y": 0.06
    },
    "bbox_height_ratio": 0.39,
    "fps": 18.7
  },
  "gimbal": {
    "active": true,
    "pitch_deg": -18.4,
    "mode": "visual"
  },
  "setpoint": {
    "vx": 0.31,
    "vy": 0.02,
    "vz": 0.0,
    "yaw_rate": -0.03,
    "z_target": -2.5
  },
  "permissions": {
    "can_switch_domain": true,
    "can_start_follow": true,
    "can_hold": true,
    "can_change_height": true,
    "blocked_reason": ""
  }
}
```

前端按钮只读取 `permissions`，不要自行推断能否起飞、切换或跟随。

### PATCH /api/v1/follow/config

```json
{
  "air_mode": "fixed_altitude",
  "height_m": 2.8,
  "target_point": {
    "x": 0.42,
    "y": 0.58
  }
}
```

规则：

- `height_m` 必须在能力范围内；
- `target_point.x/y` 必须在 `[0,1]`；
- 滑条修改只改变高度目标，不重复调用 Takeoff；
- 高度变化采用斜坡限制。

### POST /api/v1/domain

请求：

```json
{"domain":"air"}
```

立即返回：

```http
202 Accepted
```

```json
{
  "accepted": true,
  "operation_id": "op-17401",
  "operation": {
    "type": "transition_to_air",
    "stage": "queued"
  }
}
```

Ground → Air：

```text
HOLD
→ Rover零速度
→ 确认landed
→ 切换Quad
→ 等待ACK和EXTENDED_SYS_STATE=MC
→ Arm
→ Takeoff到height_m
→ Air HOLD
```

Air → Ground：

```text
HOLD
→ Land
→ 等待ON_GROUND
→ 普通Disarm
→ 切换Rover
→ 等待EXTENDED_SYS_STATE=FW
→ Ground HOLD
```

切换完成后不自动开始跟随。

### POST /api/v1/follow/start

后端检查：

```text
PX4 connected
没有正在执行的陆空切换
actual_shape与desired_domain一致
Air时已经armed并IN_AIR
目标存在且新鲜
Offboard预发送完成
Offboard已确认
```

成功：

```json
{
  "accepted": true,
  "follow_state": "following"
}
```

失败：

```http
409 Conflict
```

```json
{
  "accepted": false,
  "error_code": "TARGET_NOT_FOUND",
  "message": "No fresh person target"
}
```

### POST /api/v1/follow/hold

```json
{
  "accepted": true,
  "follow_state": "hold"
}
```

控制线程下一周期立即发送中立或定高 HOLD setpoint。

## 6. 控制租约和手机失联保护

建议增加单一控制者租约，避免两个手机或两个标签页同时控制。

### POST /api/v1/control/acquire

```json
{
  "client_id": "phone-a23d"
}
```

响应：

```json
{
  "accepted": true,
  "control_token": "random-token",
  "lease_timeout_ms": 2000
}
```

### POST /api/v1/control/heartbeat

请求头：

```text
X-Control-Token: <token>
```

前端每 `500 ms` 调用一次。

两秒没有有效心跳：

```text
follow_state → hold
Ground → vx/vy=0
Air level → zero velocity/yaw-rate
Air fixed altitude → zero horizontal/yaw-rate并继续保持高度
```

GET 请求不得刷新控制租约。

## 7. 前端交互

### Ground/Air

点击后先进入 HOLD，再调用 `/api/v1/domain`。切换中禁用模式、高度和 Start Follow，并显示：

```text
Switching to Quad
Arming
Taking off 1.2 / 2.5 m
Landing
Switching to Rover
```

### Air mode

`gimbal_level`：

- 高度滑条禁用；
- 云台保持水平；
- 飞行器升降跟踪人物。

`fixed_altitude`：

- 高度滑条启用；
- 飞行器保持滑条高度；
- 云台俯仰跟踪人物。

切换 Air mode 时先 HOLD，应用新模式后由用户再次按 Start Follow。

### Height slider

- 拖动时先更新本地数值；
- `pointerup/change` 时发送，或 100–200 ms debounce；
- 同时显示“目标高度”和“实际高度”；
- 后端限制高度变化速率。

### Start Follow / HOLD

```text
hold      → 显示 Start Following
following → 显示 HOLD
```

失败原因直接显示后端 `message`。

### Target point

推荐允许点击视频设置人物目标位置：

```javascript
x = clickX / displayedVideoWidth
y = clickY / displayedVideoHeight
```

发送：

```json
{
  "target_point": {
    "x": 0.38,
    "y": 0.60
  }
}
```

## 8. 后端模块

```text
control_api.py
  HTTP接口
  JSON校验
  ControlLease
  期望状态

follow_manager.py
  陆空切换状态机
  起飞/降落
  Start/Hold
  operation状态

visual_velocity_controller.py
  Ground vx/vy
  Air level vx/vy/vz/yaw_rate
  Air fixed-altitude vx/vy/z/yaw_rate

gimbal_controller.py
  固定水平
  视觉Pitch

px4_link.py
  Arm/Disarm
  Takeoff/Land
  Quad/Rover切换
  Offboard setpoint
  状态确认
  UDP地面站桥

main.py
  跟踪
  MJPEG
  遥测发布
  控制状态快照
```

## 9. 对现有 FollowState 的修改

保留：

```text
线程锁
严格bool校验
POST心跳
2秒watchdog
HTTP线程不直接调用飞控
```

字段改为：

```python
desired_domain
air_mode
follow_state
height_m
target_point_x
target_point_y
```

删除含义模糊的：

```python
mode = "pitch"
```

改成：

```python
air_mode = "fixed_altitude"
```

新增：

```python
actual_shape
operation_type
operation_stage
operation_error
armed
landed
flight_mode
current_height_m
gimbal_pitch_deg
```
