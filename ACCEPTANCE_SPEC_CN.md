# 陆空视觉跟随前端 V3.2 验收要点

## P0

- 控制页 `:8080` 和 MJPEG `:8000/stream` 可同时使用；
- HTTP 线程不直接等待 PX4 起飞、降落或形态切换；
- `desired_domain` 与 `actual_shape` 分开显示；
- Ground → Air 完成 Quad 切换、Arm、Takeoff 后进入 HOLD；
- Air → Ground 完成 Land、On Ground、普通 Disarm、Rover 切换；
- Ground 跟随只发送 Rover `vx/vy`；
- Air 镜头水平发送 Quad `vx/vy/vz/yaw_rate`；
- Air 定高发送 Quad local-NED `z/vx/vy/yaw_rate`；
- 定高改变高度时采用斜坡，不重复 Takeoff；
- 镜头水平时云台固定，定高时云台根据人物垂直误差调整；
- Start Follow 前 setpoint 预发送不少于 1.2 秒并确认 Offboard；
- HOLD 后一周期内进入零速度或定高保持；
- 目标丢失、PX4 断线、浏览器 2 秒失联均自动 HOLD；
- Quad 空中时任何 watchdog 都不得直接 Disarm；
- 两个浏览器不能同时获得控制租约；
- QGC UDP 14550/14551 双向工作；
- 云台机械范围无顶死。

## P1

- 点击视频设置目标点，板载和网页标记一致；
- 前端显示陆空转换进度和失败原因；
- 高度滑条显示目标高度和实际高度；
- 模式切换自动进入 HOLD；
- MJPEG 故障不终止跟踪和 PX4 通信；
- 连续满载运行 1 小时无崩溃。
