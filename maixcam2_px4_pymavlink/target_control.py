"""视觉目标误差到 PX4 机体系速度设定值的转换。"""

from __future__ import annotations

from dataclasses import dataclass

import config
from target_store import TargetObservation


@dataclass
class BodyVelocitySetpoint:
    # MAV_FRAME_BODY_NED:
    # vx 向前为正，vy 向右为正，vz 向下为正。
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    yaw_rate: float = 0.0


def clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def target_to_setpoint(target: TargetObservation) -> BodyVelocitySetpoint:
    if (
        not target.valid
        or target.image_width <= 0
        or target.image_height <= 0
    ):
        return BodyVelocitySetpoint()

    error_x = (
        target.center_x - target.image_width / 2.0
    ) / (target.image_width / 2.0)

    error_y = (
        target.center_y - target.image_height / 2.0
    ) / (target.image_height / 2.0)

    # 图像目标在右侧：正 yaw_rate。
    yaw_rate = config.YAW_KP * error_x

    # 图像目标在下方：MAV_FRAME_BODY_NED 的正 vz 表示向下。
    vz = config.VERTICAL_KP * error_y

    # 预留前后、左右控制。默认系数为 0，不产生水平运动。
    vx = config.FORWARD_KP * 0.0
    vy = config.RIGHT_KP * error_x

    return BodyVelocitySetpoint(
        vx=clamp(
            vx,
            -config.MAX_FORWARD_SPEED_MPS,
            config.MAX_FORWARD_SPEED_MPS,
        ),
        vy=clamp(
            vy,
            -config.MAX_RIGHT_SPEED_MPS,
            config.MAX_RIGHT_SPEED_MPS,
        ),
        vz=clamp(
            vz,
            -config.MAX_VERTICAL_SPEED_MPS,
            config.MAX_VERTICAL_SPEED_MPS,
        ),
        yaw_rate=clamp(
            yaw_rate,
            -config.MAX_YAW_RATE_RAD_S,
            config.MAX_YAW_RATE_RAD_S,
        ),
    )
