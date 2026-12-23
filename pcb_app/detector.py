"""Adapter around the trained YOLO component detector.

The weights path comes from $PCB_WEIGHTS (default weights/best.pt). Nothing
heavy happens at import: ultralytics is imported and the model is loaded on
the first detect() call, once.
"""
from __future__ import annotations

import importlib.util
import os
import threading
from pathlib import Path

DEFAULT_WEIGHTS = "weights/best3.pt"


class DetectorError(RuntimeError):
    """The detector cannot run: weights or ultralytics are missing, or loading failed."""


def weights_path() -> Path:
    return Path(os.environ.get("PCB_WEIGHTS", DEFAULT_WEIGHTS))


class YoloDetector:
    def __init__(self, weights: str | Path | None = None):
        self._weights = Path(weights) if weights is not None else None
        self._model = None
        self._lock = threading.Lock()

    @property
    def weights(self) -> Path:
        return self._weights if self._weights is not None else weights_path()

    def describe(self) -> dict:
        """Status for the UI, without loading anything."""
        return {
            "weights": str(self.weights),
            "weights_found": self.weights.is_file(),
            "ultralytics_installed": importlib.util.find_spec("ultralytics") is not None,
            "loaded": self._model is not None,
        }

    def _load(self):
        with self._lock:
            if self._model is not None:
                return self._model
            missing = []
            if not self.weights.is_file():
                missing.append(f"model weights not found at {self.weights} "
                               "(copy best.pt there or set PCB_WEIGHTS to its path)")
            if importlib.util.find_spec("ultralytics") is None:
                missing.append("the ultralytics package is not installed (pip install ultralytics)")
            if missing:
                raise DetectorError("Detector unavailable: " + "; ".join(missing) + ".")
            from ultralytics import YOLO

            try:
                self._model = YOLO(str(self.weights))
            except Exception as e:  # noqa: BLE001  (surface any load failure clearly)
                raise DetectorError(f"Could not load model weights {self.weights}: {e}") from e
            return self._model

    def detect(self, image_path: str | Path, conf: float = 0.25) -> list[dict]:
        """Detections as [{"name", "confidence", "box": [x1, y1, x2, y2]}], box in image pixels."""
        model = self._load()
        results = model.predict(str(image_path), conf=float(conf), verbose=False)
        out: list[dict] = []
        for r in results:
            names = r.names if getattr(r, "names", None) else model.names
            boxes = r.boxes
            if boxes is None or len(boxes) == 0:
                continue
            for xyxy, c, k in zip(boxes.xyxy.tolist(), boxes.conf.tolist(), boxes.cls.tolist()):
                out.append({
                    "name": str(names[int(k)]),
                    "confidence": round(float(c), 4),
                    "box": [round(float(v), 1) for v in xyxy],
                })
        return out


_default: YoloDetector | None = None


def default_detector() -> YoloDetector:
    global _default
    if _default is None:
        _default = YoloDetector()
    return _default


def detect(image_path: str | Path, conf: float = 0.25) -> list[dict]:
    """Run the default detector (weights from $PCB_WEIGHTS, loaded on first use)."""
    return default_detector().detect(image_path, conf)
