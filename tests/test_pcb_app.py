"""Tests for the detector web app. No network, no model weights, no server."""
import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PIL import Image

from pcb_app.annotate import class_colour, draw_detections
from pcb_app.app import MAX_UPLOAD_BYTES, create_app
from pcb_app.summary import summarize

ROOT = Path(__file__).resolve().parent.parent

DETECTIONS = [
    {"name": "resistor", "confidence": 0.41, "box": [10.0, 10.0, 30.0, 20.0]},
    {"name": "capacitor", "confidence": 0.93, "box": [40.0, 5.0, 60.0, 25.0]},
    {"name": "resistor", "confidence": 0.12, "box": [70.0, 30.0, 90.0, 40.0]},
    {"name": "ic", "confidence": 0.77, "box": [5.0, 30.0, 50.0, 45.0]},
    {"name": "resistor", "confidence": 0.66, "box": [60.0, 30.0, 80.0, 40.0]},
]


class FakeDetector:
    def __init__(self, detections=DETECTIONS):
        self.detections = detections
        self.calls = []

    def detect(self, image_path, conf):
        self.calls.append((Path(image_path), conf))
        return [dict(d) for d in self.detections if d["confidence"] >= conf]


def _image_bytes(fmt="PNG", size=(120, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 90, 50)).save(buf, fmt)
    return buf.getvalue()


@pytest.fixture
def fake():
    return FakeDetector()


@pytest.fixture
def app(fake, tmp_path):
    app = create_app(detector=fake)
    app.config.update(TESTING=True, UPLOAD_FOLDER=str(tmp_path / "uploads"))
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def _post(client, url, data=None, name="board.png", conf="0.25"):
    payload = {"image": (io.BytesIO(_image_bytes() if data is None else data), name)}
    if conf is not None:
        payload["conf"] = conf
    return client.post(url, data=payload, content_type="multipart/form-data")


# ---------------------------------------------------------------- summary


def test_summarize_filters_sorts_and_counts():
    s = summarize(DETECTIONS, 0.4)
    assert [d["confidence"] for d in s["detections"]] == [0.93, 0.77, 0.66, 0.41]
    assert s["counts"] == {"resistor": 2, "capacitor": 1, "ic": 1}
    assert list(s["counts"]) == ["resistor", "capacitor", "ic"]
    assert s["total"] == 4
    assert s["conf_threshold"] == 0.4


def test_summarize_keeps_detection_exactly_at_threshold_and_handles_empty():
    assert summarize([{"name": "ic", "confidence": 0.5, "box": [0, 0, 1, 1]}], 0.5)["total"] == 1
    assert summarize([], 0.25) == {"detections": [], "counts": {}, "total": 0, "conf_threshold": 0.25}


# ---------------------------------------------------------------- routes


def test_index_shows_upload_form(client):
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'action="/detect"' in html and 'enctype="multipart/form-data"' in html
    assert 'type="file"' in html and 'name="image"' in html
    assert 'type="range"' in html and 'min="0.05"' in html and 'max="0.95"' in html and 'value="0.25"' in html
    assert "20 MB" in html


def test_api_detect_returns_summary_json(client, fake, app):
    r = _post(client, "/api/detect", conf="0.4")
    assert r.status_code == 200
    assert r.get_json() == {
        "detections": [
            {"name": "capacitor", "confidence": 0.93, "box": [40.0, 5.0, 60.0, 25.0]},
            {"name": "ic", "confidence": 0.77, "box": [5.0, 30.0, 50.0, 45.0]},
            {"name": "resistor", "confidence": 0.66, "box": [60.0, 30.0, 80.0, 40.0]},
            {"name": "resistor", "confidence": 0.41, "box": [10.0, 10.0, 30.0, 20.0]},
        ],
        "counts": {"resistor": 2, "capacitor": 1, "ic": 1},
        "total": 4,
        "conf_threshold": 0.4,
    }
    (path, conf), = fake.calls
    assert conf == 0.4 and path.is_file() and path.parent == Path(app.config["UPLOAD_FOLDER"])


def test_detect_page_renders_results_and_writes_annotated_image(client, app):
    upload_dir = Path(app.config["UPLOAD_FOLDER"])
    assert not upload_dir.exists()
    r = _post(client, "/detect")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    annotated = list(upload_dir.glob("*_annotated.jpg"))
    assert len(annotated) == 1
    assert f'src="/results/{annotated[0].name}"' in html
    for text in ("capacitor", "0.93", "40, 5, 60, 25", "<th>Total</th><th class=\"num\">4</th>"):
        assert text in html
    served = client.get(f"/results/{annotated[0].name}")
    assert served.status_code == 200
    with Image.open(io.BytesIO(served.data)) as img:
        assert img.format == "JPEG" and img.size == (120, 60)


def test_default_confidence_is_used_when_field_missing(client, fake):
    assert _post(client, "/api/detect", conf=None).get_json()["conf_threshold"] == 0.25
    assert fake.calls[0][1] == 0.25


@pytest.mark.parametrize("url", ["/detect", "/api/detect"])
def test_non_image_upload_is_rejected(client, fake, url):
    r = _post(client, url, data=b"%PDF-1.7 not an image", name="board.pdf")
    assert r.status_code == 400
    assert "not a JPEG or PNG image" in r.get_data(as_text=True)
    assert fake.calls == []


def test_image_in_other_format_is_rejected(client):
    r = _post(client, "/api/detect", data=_image_bytes("GIF"), name="board.gif")
    assert r.status_code == 400
    assert r.get_json() == {"error": "board.gif is a GIF image; only JPEG and PNG are accepted."}


@pytest.mark.parametrize("size", [MAX_UPLOAD_BYTES + 1, MAX_UPLOAD_BYTES + 2_000_000])
def test_oversized_upload_is_rejected(client, fake, size):
    r = _post(client, "/api/detect", data=b"\0" * size, name="huge.png")
    assert r.status_code == 400
    assert "20 MB" in r.get_json()["error"]
    assert fake.calls == []


def test_oversized_upload_on_page_route_is_rejected(client):
    r = _post(client, "/detect", data=b"\0" * (MAX_UPLOAD_BYTES + 1), name="huge.jpg")
    assert r.status_code == 400
    assert "Upload rejected" in r.get_data(as_text=True)


@pytest.mark.parametrize("conf", ["0.01", "1.5", "abc"])
def test_out_of_range_confidence_is_rejected(client, conf):
    assert _post(client, "/api/detect", conf=conf).status_code == 400


def test_missing_file_is_rejected(client):
    r = client.post("/api/detect", data={"conf": "0.3"}, content_type="multipart/form-data")
    assert r.status_code == 400 and "No image uploaded" in r.get_json()["error"]


def test_detector_failure_is_a_readable_503(app, tmp_path):
    class Broken:
        def detect(self, image_path, conf):
            raise RuntimeError("weights missing")

    app = create_app(detector=Broken())
    app.config["UPLOAD_FOLDER"] = str(tmp_path / "u")
    r = _post(app.test_client(), "/api/detect")
    assert r.status_code == 503 and "weights missing" in r.get_json()["error"]


def test_exif_rotated_photo_is_stored_upright(client, fake):
    img = Image.new("RGB", (80, 40))
    exif = img.getexif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to display
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    assert _post(client, "/api/detect", data=buf.getvalue(), name="phone.jpg").status_code == 200
    with Image.open(fake.calls[0][0]) as stored:
        assert stored.size == (40, 80)


# ---------------------------------------------------------------- annotation


def test_class_colours_are_fixed_and_distinct():
    assert class_colour("Resistor") == class_colour("resistor")
    assert class_colour("connector") == class_colour("connector")
    known = ["capacitor", "resistor", "ic", "diode", "transistor", "mosfet", "bga"]
    assert len({class_colour(n) for n in known}) == len(known)


def test_draw_detections_keeps_size_and_marks_box(tmp_path):
    src = tmp_path / "in.png"
    Image.new("RGB", (200, 100), (0, 0, 0)).save(src)
    out = draw_detections(src, [{"name": "resistor", "confidence": 0.9, "box": [50, 40, 150, 90]}],
                          tmp_path / "out.jpg")
    with Image.open(out) as img:
        assert img.size == (200, 100)
        r, g, b = img.getpixel((100, 89))  # on the bottom edge of the box
        assert r > 150 and g < 100 and b < 100


# ---------------------------------------------------------------- detector adapter

FAKE_ULTRALYTICS = textwrap.dedent('''
    import numpy as np
    LOADS = []

    class _Boxes:
        xyxy = np.array([[10.04, 20.0, 30.0, 40.26], [1.0, 2.0, 3.0, 4.0]])
        conf = np.array([0.876543, 0.5])
        cls = np.array([1.0, 0.0])

        def __len__(self):
            return 2

    class _Result:
        names = {0: "capacitor", 1: "resistor"}
        boxes = _Boxes()

    class YOLO:
        names = {0: "capacitor", 1: "resistor"}

        def __init__(self, path):
            LOADS.append(path)

        def predict(self, source, conf, verbose):
            return [_Result()]
''')


def _run_isolated(tmp_path, script, weights):
    """Run script in a fresh interpreter where a fake ultralytics package is importable."""
    pkg = tmp_path / "fakepkgs" / "ultralytics"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(FAKE_ULTRALYTICS)
    env = {**os.environ, "PCB_WEIGHTS": str(weights),
           "PYTHONPATH": os.pathsep.join([str(pkg.parent), str(ROOT)])}
    proc = subprocess.run([sys.executable, "-c", textwrap.dedent(script)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_missing_weights_raise_clear_error_without_importing_ultralytics(tmp_path):
    missing = tmp_path / "weights" / "best3.pt"
    out = _run_isolated(tmp_path, '''
        import json, sys
        import pcb_app.app
        import pcb_app.detector as d
        pcb_app.app.create_app()
        imported_at_start = "ultralytics" in sys.modules
        try:
            d.detect("board.jpg", 0.25)
            error = None
        except d.DetectorError as e:
            error = str(e)
        print(json.dumps({"imported_at_start": imported_at_start, "error": error,
                          "imported_after": "ultralytics" in sys.modules}))
    ''', missing)
    assert out["imported_at_start"] is False
    assert out["imported_after"] is False
    assert out["error"] is not None
    assert f"model weights not found at {missing}" in out["error"]
    assert "PCB_WEIGHTS" in out["error"]


def test_adapter_loads_once_and_uses_model_class_names(tmp_path):
    weights = tmp_path / "best3.pt"
    weights.write_bytes(b"fake")
    out = _run_isolated(tmp_path, '''
        import json, sys
        import pcb_app.detector as d
        first = d.detect("board.jpg", 0.3)
        second = d.detect("board.jpg", 0.3)
        print(json.dumps({"first": first, "same": first == second,
                          "loads": len(sys.modules["ultralytics"].LOADS)}))
    ''', weights)
    assert out["loads"] == 1 and out["same"]
    assert out["first"] == [
        {"name": "resistor", "confidence": 0.8765, "box": [10.0, 20.0, 30.0, 40.3]},
        {"name": "capacitor", "confidence": 0.5, "box": [1.0, 2.0, 3.0, 4.0]},
    ]
