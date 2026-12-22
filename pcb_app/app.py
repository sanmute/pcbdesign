"""Local Flask interface for the PCB component detector.

Run with:  flask --app pcb_app.app run --debug
(Flask finds the create_app() factory; importing this module builds nothing.)
"""
from __future__ import annotations

import io
import uuid
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_from_directory
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from .annotate import draw_detections
from .summary import DEFAULT_CONF, summarize

MAX_UPLOAD_BYTES = 20_000_000  # 20 MB (metric)
CONF_MIN, CONF_MAX = 0.05, 0.95
ACCEPTED_FORMATS = {"JPEG": ".jpg", "PNG": ".png"}
EXIF_ORIENTATION = 0x0112


class UploadError(Exception):
    """A bad request from the user; shown as a 400 with this message."""


def format_size(n: int) -> str:
    """Metric (SI) size: 20 MB, 3.4 MB, 850 kB."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".removesuffix(".0") + " MB"
    return f"{n / 1000:.0f} kB"


def _read_conf() -> float:
    raw = request.form.get("conf", "").strip()
    if not raw:
        return DEFAULT_CONF
    try:
        conf = float(raw)
    except ValueError:
        raise UploadError(f"Confidence must be a number, got {raw!r}.") from None
    if not CONF_MIN <= conf <= CONF_MAX:
        raise UploadError(f"Confidence must be between {CONF_MIN} and {CONF_MAX}, got {conf}.")
    return conf


def _save_upload(upload_dir: Path) -> tuple[Path, dict]:
    file = request.files.get("image")
    if file is None or not file.filename:
        raise UploadError("No image uploaded. Choose a JPEG or PNG file.")
    data = file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(f"The file is larger than the {format_size(MAX_UPLOAD_BYTES)} limit.")
    if not data:
        raise UploadError("The uploaded file is empty.")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            probe.verify()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError):
        raise UploadError(f"{file.filename} is not a JPEG or PNG image.") from None
    if fmt not in ACCEPTED_FORMATS:
        raise UploadError(f"{file.filename} is a {fmt} image; only JPEG and PNG are accepted.")

    upload_dir.mkdir(parents=True, exist_ok=True)
    path = upload_dir / (uuid.uuid4().hex + ACCEPTED_FORMATS[fmt])
    with Image.open(io.BytesIO(data)) as img:
        width, height = img.size
        if img.getexif().get(EXIF_ORIENTATION, 1) != 1:
            # Store the photo upright so detection and display use the same pixels.
            upright = ImageOps.exif_transpose(img)
            width, height = upright.size
            upright.save(path, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
        else:
            path.write_bytes(data)
    return path, {"filename": file.filename, "format": fmt, "width": width, "height": height,
                  "size": format_size(len(data))}


def create_app(detector=None) -> Flask:
    """Build the app. Pass a detector (any object with detect(image_path, conf)) to test it."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1_000_000  # room for form overhead
    app.config["UPLOAD_FOLDER"] = str(Path(app.root_path).parent / "uploads")
    if detector is None:
        from .detector import default_detector

        detector = default_detector()
    app.extensions["pcb_detector"] = detector

    def upload_dir() -> Path:
        return Path(app.config["UPLOAD_FOLDER"])

    def wants_json() -> bool:
        return request.path.startswith("/api/")

    def fail(status: int, message: str):
        if wants_json():
            return jsonify({"error": message}), status
        return render_template("error.html", message=message, status=status), status

    @app.errorhandler(UploadError)
    def bad_upload(e):
        return fail(400, str(e))

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(e):
        return fail(400, f"The upload is larger than the {format_size(MAX_UPLOAD_BYTES)} limit.")

    def run_detection():
        conf = _read_conf()
        path, info = _save_upload(upload_dir())
        try:
            detections = detector.detect(path, conf)
        except Exception as e:  # noqa: BLE001  (model problems become a readable 503)
            return None, fail(503, f"Detection failed: {e}")
        return (path, info, summarize(detections, conf)), None

    @app.get("/")
    def index():
        describe = getattr(detector, "describe", None)
        return render_template("index.html", status=describe() if describe else None,
                               conf=DEFAULT_CONF, conf_min=CONF_MIN, conf_max=CONF_MAX,
                               max_size=format_size(MAX_UPLOAD_BYTES))

    @app.post("/detect")
    def detect_page():
        done, error = run_detection()
        if error:
            return error
        path, info, summary = done
        annotated = draw_detections(path, summary["detections"], path.with_name(path.stem + "_annotated.jpg"))
        return render_template("result.html", image=annotated.name, info=info, summary=summary)

    @app.post("/api/detect")
    def detect_api():
        done, error = run_detection()
        if error:
            return error
        return jsonify(done[2])

    @app.get("/results/<path:filename>")
    def results(filename):
        return send_from_directory(upload_dir(), filename)

    @app.errorhandler(HTTPException)
    def http_error(e):
        return fail(e.code or 500, e.description or e.name)

    return app

