# V3.2 修改记录

相对 V3.1：

- 新增手机控制页 `:8080`；
- 新增 `/api/v1/*` JSON API；
- 新增单一浏览器控制租约和 2 秒 watchdog；
- 新增异步 `FollowManager`；
- 新增 Ground → Air 自动切换、Arm、Takeoff；
- 新增 Air → Ground 自动 Land、Disarm、切换 Rover；
- 新增 Start Follow / HOLD；
- 新增镜头水平模式；
- 新增定高 + 云台俯仰模式；
- 新增 local-NED `z + vx/vy + yaw_rate` setpoint；
- 新增高度滑条和高度斜坡；
- 新增点击视频设置目标点；
- Gimbal v2 改为由网页模式动态控制；
- 保留 MJPEG 和 QGC UDP 双向桥；
- 合并 COMMAND_ACK `None` 修复；
- 删除旧的配置开关式自动跟随入口，跟随只由 API 状态机启动；
- 仍未使用 `MANUAL_CONTROL`、VIO、SLAM 或 ODOMETRY。
