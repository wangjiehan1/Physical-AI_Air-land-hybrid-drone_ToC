# MaixCAM2 + Mini Quad/Rover 人员跟随前端 V3.2

本版把手机前端和飞控状态机合并进 V3.1：

```text
http://MaixCAM2_IP:8080/        手机控制页
http://MaixCAM2_IP:8000/stream  MJPEG图传
```

## 1. 已实现功能

- Ground / Air 陆空切换；
- Ground 人员跟随；
- Air「镜头水平」跟随；
- Air「定高跟随」；
- 高度滑条，范围默认 0.5–5.0 m；
- 点击视频设置人员目标画面点；
- 开始跟随 / HOLD；
- 2 秒手机控制失联自动 HOLD；
- Ground → Air 自动切 Quad、Arm、Takeoff；
- Air → Ground 自动 Land、Disarm、切 Rover；
- MAVLink Gimbal v2 控制 MAIN5 Pitch；
- MJPEG、LCD、PX4 遥测和 UDP QGC 转发；
- 控制租约，阻止两个浏览器同时控制。

## 2. 三种模式

### Ground Follow

Rover 最终发送：

```text
SET_POSITION_TARGET_LOCAL_NED
MAV_FRAME_LOCAL_NED
有效字段：vx、vy
```

人员相对目标点的纵向误差生成速度；横向误差生成业务 yaw-rate 请求，再转换为目标航向和 `vx/vy`。

### Air / 镜头水平

```text
云台保持水平
人物左右误差 → Quad yaw_rate
人物上下误差 → Quad vz
人物框大小   → Quad前后速度
```

该模式不使用高度滑条。

### Air / 定高跟随

```text
高度滑条 → local NED z目标
人物左右误差 → Quad yaw_rate
人物框大小   → Quad水平速度
人物上下误差 → 云台Pitch
```

固定高度消息启用：

```text
z、vx、vy、yaw_rate
```

`x/y position、vz、acceleration、yaw` 均忽略。机体前向速度根据当前 yaw 转换为 NED `vx/vy`。

## 3. HOLD

HOLD 不关闭检测，也不在空中 Disarm。

```text
Ground：vx=0，vy=0
Air镜头水平：vx=vy=vz=yaw_rate=0
Air定高：水平速度和yaw_rate为0，继续保持高度，云台可继续跟踪
```

## 4. 安装

上传目录到：

```text
/root/maixcam2_px4_person_follow_frontend_v32
```

运行：

```bash
cd /root/maixcam2_px4_person_follow_frontend_v32
chmod +x *.sh
./install.sh
./run_foreground.sh
```

浏览器打开：

```text
http://MaixCAM2_IP:8080/
```

## 5. 前端操作

### 切换 Air

页面会异步执行：

```text
HOLD
→ Rover零速度
→ Rover普通Disarm（如已Arm）
→ 切换Quad
→ 记录地面local-z基准
→ Arm
→ Takeoff到滑条高度
→ Air HOLD
```

切换完成后不会自动跟随，需要再次点击「开始跟随」。

### 切换 Ground

```text
HOLD
→ Land
→ 等待ON_GROUND
→ 普通Disarm
→ 切换Rover
→ Ground HOLD
```

### 开始跟随

- Ground：如果 Rover 未 Arm，系统先普通 Arm；
- 控制器先连续发送 HOLD setpoint 至少 1.2 秒；
- 请求 Offboard 并确认；
- 目标仍有效后才进入 Following。

## 6. 控制租约

网页打开后自动申请一个控制 token，每 500 ms 发送心跳。

```text
2秒无心跳 → 自动HOLD
```

GET 状态请求不会刷新 watchdog。另一个浏览器在租约有效时只能只读。

注意：这不是互联网身份认证，只用于局域网内避免多页面抢控制。不要把 8080 端口暴露到公网。

## 7. 目标点

默认：

```python
TARGET_POINT_X_NORM = 0.50
TARGET_POINT_Y_NORM = 0.55
```

可以直接点击视频修改。坐标定义：

```text
(0,0) 左上
(1,1) 右下
```

## 8. 起飞高度要求

前端滑条的高度是相对地面爬升高度。`arm_and_takeoff()` 读取当前 `GLOBAL_POSITION_INT.alt`（AMSL），计算目标 AMSL 后发送 `MAV_CMD_NAV_TAKEOFF`。

没有新鲜 global altitude 时会拒绝自动起飞。定高模式还要求 Ground → Air 过程中成功记录本地 `ground_reference_z`。

## 9. QGroundControl

```text
PX4 → MaixCAM2 → UDP 14550 → QGC
QGC → UDP 14551 → MaixCAM2 → PX4
```

Wi-Fi 环境建议将：

```python
GCS_BROADCAST_ADDRESS = "地面站电脑IP"
GCS_ALLOWED_SOURCE_IPS = ["地面站电脑IP"]
```

改成单播，连接和参数加载会比 `255.255.255.255` 广播更快。

## 10. 开机自启

```bash
./install_service.sh
systemctl status maixcam2-px4-person-follow-v32.service
journalctl -u maixcam2-px4-person-follow-v32.service -f
```

## 11. 安全顺序

1. 不接电机验证网页、状态和目标点；
2. 拆桨验证 Arm、模式、Takeoff/Land ACK；
3. 架空车轮验证 Ground 跟随；
4. Actuator Test 验证云台范围和方向；
5. 系留验证 Air 切换、起飞、定高和降落；
6. 最后在受控场地低速实测。

禁止在空中直接 Disarm，禁止同时运行 `main.py` 和 `control_cli.py`，禁止让 QGC 和机载程序同时发送相互冲突的 Offboard setpoint。
