"""Run Ghidra headless on a firmware image and collect the raw evidence JSON.

Ghidra is found through GHIDRA_INSTALL_DIR. Since Ghidra 12, Python
GhidraScripts only run when Ghidra is started through PyGhidra, so the
headless analyzer is launched the way support/pyghidraRun -H does it:

    <pyghidra python> -m pyghidra.ghidra_launch --install-dir <ghidra> \\
        ghidra.app.util.headless.AnalyzeHeadless <analyzeHeadless arguments>

That is the class support/analyzeHeadless starts, with the same arguments.
The PyGhidra python is the virtual environment Ghidra's own launcher creates
(<user settings>/venv), or firmware.pyghidra_python in the config.

The project lives in a temporary folder that is deleted after the run; the
analyzer is also told -deleteProject.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .chip_profiles import ChipProfile, hexaddr
from .firmware_image import FirmwareImage

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "firmware" / "ghidra_scripts"
PRE_SCRIPT = "prepare_firmware.py"
POST_SCRIPT = "export_evidence.py"
PROJECT_NAME = "pcb_place_fw"
HEADLESS_CLASS = "ghidra.app.util.headless.AnalyzeHeadless"
RAW_FORMAT = "pcb-place firmware_raw"
DEFAULT_TIMEOUT_S = 600
LOG_TAIL_LINES = 25


class GhidraError(RuntimeError):
    pass


@dataclass(frozen=True)
class GhidraInstall:
    root: Path
    version: str
    release: str
    python: Path

    @property
    def analyze_headless(self) -> Path:
        return self.root / "support" / "analyzeHeadless"


def read_properties(path: Path) -> dict[str, str]:
    props = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "!")) and "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
    return props


def default_pyghidra_python(root: Path, props: dict[str, str], env: dict[str, str]) -> Path:
    """The venv Ghidra's pyghidra_launcher.py creates in the user settings folder."""
    name = props.get("application.name", "Ghidra").replace(" ", "").lower()
    versioned = f"{name}_{props.get('application.version', '')}_{props.get('application.release.name', '')}"
    if env.get("XDG_CONFIG_HOME"):
        settings = Path(env["XDG_CONFIG_HOME"]) / name / versioned
    elif platform.system() == "Darwin":
        settings = Path.home() / "Library" / name / versioned
    elif platform.system() == "Windows":
        settings = Path(env.get("APPDATA", Path.home())) / name / versioned
    else:
        settings = Path.home() / ".config" / name / versioned
    exe = "Scripts/python.exe" if platform.system() == "Windows" else "bin/python3"
    return settings / "venv" / exe


def find_ghidra(fw_config: dict | None = None, env: dict[str, str] | None = None) -> GhidraInstall:
    env = dict(os.environ) if env is None else env
    fw_config = fw_config or {}
    value = env.get("GHIDRA_INSTALL_DIR", "").strip()
    if not value:
        raise GhidraError("GHIDRA_INSTALL_DIR is not set. Set it to the Ghidra install folder (the one that "
                          "holds support/analyzeHeadless), for example: "
                          "export GHIDRA_INSTALL_DIR=~/Applications/ghidra_12.2_PUBLIC")
    root = Path(value).expanduser()
    props_path = root / "Ghidra" / "application.properties"
    if not props_path.is_file() or not (root / "support" / "analyzeHeadless").is_file():
        raise GhidraError(f"GHIDRA_INSTALL_DIR={value} is not a Ghidra install: expected "
                          "Ghidra/application.properties and support/analyzeHeadless in it")
    props = read_properties(props_path)
    version = props.get("application.version", "unknown")
    release = props.get("application.release.name", "")

    configured = fw_config.get("pyghidra_python")
    python = Path(configured).expanduser() if configured else default_pyghidra_python(root, props, env)
    wheels = root / "Ghidra" / "Features" / "PyGhidra" / "pypkg" / "dist"
    setup = (f"create it once with: python3 -m venv {python.parent.parent} && "
             f"{python} -m pip install --no-index -f {wheels} pyghidra "
             f"(or run {root / 'support' / 'pyghidraRun'} once and accept the Ghidra virtual environment)")
    if not python.is_file():
        raise GhidraError(f"Ghidra {version} runs the Python evidence scripts only through PyGhidra, and its "
                          f"Python environment was not found at {python}; {setup}")
    check = subprocess.run([str(python), "-c", "import pyghidra"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
    if check.returncode != 0:
        raise GhidraError(f"PyGhidra is not installed in {python}; {setup}")
    return GhidraInstall(root=root, version=version, release=release, python=python)


def headless_args(project_dir: str, binary: str, params: str, profile: ChipProfile,
                  timeout_s: int, scripts_dir: str = str(SCRIPTS_DIR)) -> list[str]:
    """analyzeHeadless arguments, checked against the Ghidra 12.2 analyzeHeadlessREADME."""
    return [
        project_dir, PROJECT_NAME,
        "-import", binary,
        "-loader", "BinaryLoader",
        "-loader-baseAddr", hexaddr(profile.load_base),
        "-loader-blockName", "flash",
        "-processor", profile.processor,
        "-scriptPath", scripts_dir,
        "-preScript", PRE_SCRIPT, params,
        "-postScript", POST_SCRIPT, params,
        "-analysisTimeoutPerFile", str(timeout_s),
        "-deleteProject",
    ]


def display_args(profile: ChipProfile, timeout_s: int) -> list[str]:
    """The same arguments with the temporary paths replaced by placeholders, for reports."""
    return headless_args("<temp project dir>", "<firmware>.bin", "<params.json>", profile, timeout_s,
                         scripts_dir="firmware/ghidra_scripts")


def _tail(text: str, n: int = LOG_TAIL_LINES) -> str:
    return "\n".join(text.splitlines()[-n:])


def run_ghidra(install: GhidraInstall, image: FirmwareImage, profile: ChipProfile, out_dir: Path,
               min_string_length: int = 6, timeout_s: int = DEFAULT_TIMEOUT_S) -> dict:
    """Analyse the image, save out/firmware_raw.json and out/firmware_ghidra.log, return the raw JSON."""
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "firmware_ghidra.log"
    with tempfile.TemporaryDirectory(prefix="pcb_ghidra_") as tmp:
        tmp_path = Path(tmp)
        binary = tmp_path / f"{image.source.stem}.bin"
        binary.write_bytes(image.data)
        raw_path = tmp_path / "firmware_raw.json"
        params_path = tmp_path / "params.json"
        params_path.write_text(json.dumps({
            "load_base": profile.load_base,
            "image_size": len(image.data),
            "image_sha256": image.sha256,
            "vector_table_words": profile.vector_table_words,
            "min_string_length": min_string_length,
            "output": str(raw_path),
            "peripherals": [{"group": p.group, "name": p.name, "base": p.base, "size": p.size}
                            for p in profile.peripherals],
        }, indent=2))
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        cmd = [str(install.python), "-m", "pyghidra.ghidra_launch", "--install-dir", str(install.root),
               HEADLESS_CLASS, *headless_args(str(project_dir), str(binary), str(params_path), profile, timeout_s)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                  timeout=timeout_s + 180)
        except subprocess.TimeoutExpired as e:
            log_path.write_text((e.stdout or "") if isinstance(e.stdout, str) else "", encoding="utf-8")
            raise GhidraError(f"Ghidra did not finish within {timeout_s + 180} s; see {log_path}") from None
        log = proc.stdout + proc.stderr
        log_path.write_text(log, encoding="utf-8")
        script_errors = [line for line in log.splitlines() if "SCRIPT ERROR" in line]
        if script_errors or proc.returncode != 0 or not raw_path.is_file():
            reason = script_errors[0].strip() if script_errors else f"exit code {proc.returncode}, no evidence JSON"
            raise GhidraError(f"Ghidra headless analysis failed ({reason}). Last lines of {log_path}:\n{_tail(log)}")
        raw = json.loads(raw_path.read_text(encoding="utf-8"))

    check_raw(raw, image)
    (out_dir / "firmware_raw.json").write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return raw


def check_raw(raw: dict, image: FirmwareImage | None = None) -> None:
    """Make sure a raw JSON (fresh or loaded with --raw) is ours and, if given, belongs to this image."""
    if not isinstance(raw, dict) or raw.get("format") != RAW_FORMAT:
        raise GhidraError(f"not a firmware_raw JSON (expected \"format\": \"{RAW_FORMAT}\")")
    for key in ("ghidra_version", "program", "strings", "peripherals", "vector_table"):
        if key not in raw:
            raise GhidraError(f"firmware_raw JSON is missing {key!r}")
    if image is not None and raw["program"].get("image_sha256") != image.sha256:
        raise GhidraError("firmware_raw JSON was made from a different image "
                          f"(sha256 {raw['program'].get('image_sha256')}, this image {image.sha256})")
