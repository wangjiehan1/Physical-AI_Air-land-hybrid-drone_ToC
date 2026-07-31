"""
YOLO 与 MAVLink 的接口层。

把你现有 yolo_worker 的检测结果传给 publish_detection()。
本文件不负责加载模型，避免与具体 YOLO 模型和 MaixPy API 强绑定。
"""

from __future__ import annotations

from target_store import TargetStore


class YoloBridge:
    def __init__(self, target_store: TargetStore) -> None:
        self.target_store = target_store

    def publish_detection(
        self,
        *,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        confidence: float,
        class_id: int,
        track_id: int = -1,
        image_width: int = 448,
        image_height: int = 448,
        distance_m: float | None = None,
    ) -> None:
        center_x = (x1 + x2) / 2.0
        center_y = (y1 + y2) / 2.0

        self.target_store.update(
            center_x=center_x,
            center_y=center_y,
            width=max(0.0, x2 - x1),
            height=max(0.0, y2 - y1),
            confidence=confidence,
            class_id=class_id,
            track_id=track_id,
            image_width=image_width,
            image_height=image_height,
            distance_m=distance_m,
        )

    def publish_no_target(self) -> None:
        self.target_store.clear()
