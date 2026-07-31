"""线程安全的最新视觉目标缓存。"""

from __future__ import annotations

from dataclasses import dataclass, replace
import threading
import time


@dataclass
class TargetObservation:
    valid: bool = False
    class_id: int = -1
    track_id: int = -1
    confidence: float = 0.0

    center_x: float = 0.0
    center_y: float = 0.0
    width: float = 0.0
    height: float = 0.0

    image_width: int = 448
    image_height: int = 448
    distance_m: float | None = None
    timestamp_monotonic: float = 0.0


class TargetStore:
    """YOLO 线程写入，MAVLink 控制线程读取。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._target = TargetObservation()

    def update(
        self,
        *,
        center_x: float,
        center_y: float,
        width: float,
        height: float,
        confidence: float,
        class_id: int,
        track_id: int = -1,
        image_width: int = 448,
        image_height: int = 448,
        distance_m: float | None = None,
    ) -> None:
        target = TargetObservation(
            valid=True,
            class_id=class_id,
            track_id=track_id,
            confidence=confidence,
            center_x=center_x,
            center_y=center_y,
            width=width,
            height=height,
            image_width=image_width,
            image_height=image_height,
            distance_m=distance_m,
            timestamp_monotonic=time.monotonic(),
        )
        with self._lock:
            self._target = target

    def clear(self) -> None:
        with self._lock:
            self._target = TargetObservation(
                valid=False,
                timestamp_monotonic=time.monotonic(),
            )

    def snapshot(self) -> TargetObservation:
        with self._lock:
            return replace(self._target)
