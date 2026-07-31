# MaixCAM2 + PX4 pymavlink 项目

本项目把 MAVLink 代码拆成独立模块，并提供一键安装、启动、停止和开机启动脚本。

## 文件说明

```text
maixcam2_px4_pymavlink/
├── config.py                  # 串口、频率、控制限幅和安全开关
├── px4_mavlink.py             # PX4连接、心跳、遥测接收、设定值发送
├── target_store.py            # 线程安全的最新目标缓存
├── target_control.py          # 448×448目标误差转速度/偏航设定值
├── control_worker.py          # 20Hz控制线程
├── yolo_bridge.py             # 对接现有YOLO检测结果
├── main.py                    # 主程序
├── requirements.txt
├── install.sh                 # 安装依赖
├── run.sh                     # 启动
├── install_and_run.sh         # 一键安装并启动
├── stop.sh                    # 停止
├── install_service.sh         # 可选：安装systemd开机启动
├── deploy_windows.bat         # Windows双击部署
├── deploy_from_windows.ps1    # Windows上传和运行脚本
└── app.yaml                   # 可选：MaixPy应用打包信息
```

## 1. 接线

```text
MaixCAM2 A21 / UART4_TX  -> PX4 TELEM2_RX
MaixCAM2 A22 / UART4_RX  <- PX4 TELEM2_TX
MaixCAM2 GND             <-> PX4 GND
```

MaixCAM2 与飞控需要共地。TX/RX 必须交叉。

## 2. PX4 参数

在 QGroundControl 设置：

```text
MAV_1_CONFIG  = TELEM2
MAV_1_MODE    = Onboard
MAV_1_RATE    = 0
MAV_1_FORWARD = Disabled
SER_TEL2_BAUD = 115200
```

保存后重启飞控。某些 PX4 版本中，MAVLink 实例编号可能不同；核心要求是：
所选 MAV_n_CONFIG 指向 TELEM2，MAV_n_MODE 为 Onboard，串口波特率与程序一致。

## 3. 上传到 MaixCAM2

在电脑解压 ZIP 后，通过 SCP 上传：

```bash
scp -r maixcam2_px4_pymavlink root@MAIXCAM2_IP:/root/
```

也可以使用 WinSCP 把整个文件夹放到：

```text
/root/maixcam2_px4_pymavlink
```


## Windows 双击一键部署

确保电脑已启用 Windows OpenSSH 客户端，然后解压 ZIP，双击：

```text
deploy_windows.bat
```

输入 MaixCAM2 的 IP 地址。脚本会自动：

1. 把整个项目上传到 `/root/maixcam2_px4_pymavlink`；
2. 安装 `pymavlink` 和 `pyserial`；
3. 启动主程序。

期间可能需要输入 MaixCAM2 的 root 密码。也可以在 PowerShell 执行：

```powershell
.\deploy_from_windows.ps1 -DeviceIP 192.168.30.10
```

## 4. 一键安装并运行

SSH 登录 MaixCAM2：

```bash
ssh root@MAIXCAM2_IP
cd /root/maixcam2_px4_pymavlink
chmod +x *.sh
./install_and_run.sh
```

脚本会安装 `pymavlink` 和 `pyserial`，检查 Python 语法，然后运行主程序。

以后再次启动不需要重复安装：

```bash
cd /root/maixcam2_px4_pymavlink
./run.sh
```

停止：

```bash
cd /root/maixcam2_px4_pymavlink
./stop.sh
```

日志保存在：

```text
/root/maixcam2_px4_pymavlink/logs/
```

## 5. 默认安全状态

`config.py` 默认：

```python
CONTROL_ENABLED = False
```

此时只接收 PX4 遥测，不发送速度控制指令。

确认以下内容正常后再测试控制：

- 稳定显示 `connected=True`
- 能看到飞行模式、解锁状态和电池
- 能收到 `ATTITUDE`、`LOCAL_POSITION_NED`
- 已拆除螺旋桨或在仿真环境测试

然后修改：

```python
CONTROL_ENABLED = True
```

程序会以 20Hz 发送 `SET_POSITION_TARGET_LOCAL_NED`。程序不会自动解锁，也不会自动切换 Offboard；初期应由操作员通过 QGroundControl 控制模式。

## 6. 对接 YOLO

在你的 YOLO 线程初始化时持有 `YoloBridge`，每次检测到目标后调用：

```python
yolo_bridge.publish_detection(
    x1=box_x1,
    y1=box_y1,
    x2=box_x2,
    y2=box_y2,
    confidence=score,
    class_id=class_id,
    track_id=track_id,
    image_width=448,
    image_height=448,
)
```

没有目标时调用：

```python
yolo_bridge.publish_no_target()
```

控制线程只处理最新目标。目标超过 `TARGET_TIMEOUT_S` 未更新后视为丢失。

## 7. 开机自动运行（可选）

如果系统支持 systemd：

```bash
cd /root/maixcam2_px4_pymavlink
sudo ./install_service.sh
```

查看状态：

```bash
systemctl status maixcam2-px4-mavlink.service
```

查看日志：

```bash
journalctl -u maixcam2-px4-mavlink.service -f
```

关闭开机启动：

```bash
systemctl disable --now maixcam2-px4-mavlink.service
```

如果系统没有 systemd，可以将项目打包为 MaixPy 应用，在设备
`Settings -> Auto-Start` 中选择该应用。

## 8. 常见故障

### 未收到心跳

依次检查：

1. MaixCAM2 TX 是否连接 PX4 RX；
2. MaixCAM2 RX 是否连接 PX4 TX；
3. 是否共地；
4. PX4 的 TELEM2 是否被其他功能占用；
5. 两端波特率是否一致；
6. `/dev/ttyS4` 是否存在；
7. A21/A22 是否被其他程序占用。

检查串口：

```bash
ls -l /dev/ttyS4
```

### 找不到 maix 模块

不要使用普通 venv 启动。项目安装脚本故意使用系统 Python，
以便继续访问 MaixPy 提供的 `maix` 模块。

### pip 安装失败

先确认 MaixCAM2 已联网：

```bash
ping -c 3 pypi.org
```

然后单独执行：

```bash
python3 -m pip install --upgrade pymavlink pyserial
```

## 9. 飞行安全

首次控制测试必须拆除螺旋桨，或使用 PX4 SITL。不要在第一版程序中加入自动解锁。
视觉目标丢失、MAVLink 心跳丢失或程序异常时，应由 PX4 的 Offboard 失效保护接管。
