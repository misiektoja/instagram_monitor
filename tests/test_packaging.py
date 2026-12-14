"""Tests for the built wheel and its installed console command."""

import http.server
import os
import re
import site
import subprocess
import sys
import tempfile
import threading
import venv
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = PROJECT_ROOT / "local" / "test_artifacts"


# Creates one disposable package test directory below the project local directory
@pytest.fixture(scope="module")
def package_test_directory() -> Iterator[Path]:
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ARTIFACT_ROOT) as directory_name:
        yield Path(directory_name)


# Builds the project wheel once for package and installed-CLI tests
@pytest.fixture(scope="module")
def built_wheel(package_test_directory: Path) -> Path:
    wheel_directory = package_test_directory / "dist"
    result = subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(wheel_directory), str(PROJECT_ROOT)], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    wheels = list(wheel_directory.glob("*.whl"))
    assert len(wheels) == 1
    return wheels[0]


# Answers every package index request with 404 and records its path, so a pip run that consults an index is caught
class _RecordingIndexHandler(http.server.BaseHTTPRequestHandler):
    seen: list = []

    # Records the requested path and reports the package as missing
    def do_GET(self):
        type(self).seen.append(self.path)
        self.send_response(404)
        self.end_headers()

    # Keeps index requests out of the test output
    def log_message(self, format: str, *args) -> None:
        return


# Serves a loopback package index for the module, so a pip run that consults an index never reaches PyPI
@pytest.fixture(scope="module")
def recording_index() -> Iterator[tuple[str, list]]:
    handler = type("Handler", (_RecordingIndexHandler,), {"seen": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/simple", handler.seen
    server.shutdown()
    thread.join(timeout=5)


# Creates an isolated command environment and installs the wheel into it, returning its Python and console paths
def install_wheel(environment_directory: Path, wheel: Path, index_url: str, cache_directory: Path) -> tuple[Path, Path]:
    venv.EnvBuilder(with_pip=True, system_site_packages=True).create(environment_directory)
    python_executable = environment_directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # A fresh pip cache makes pip check for a newer pip, which the loopback index would record
    environment = dict(os.environ, PIP_INDEX_URL=index_url, PIP_CACHE_DIR=str(cache_directory))
    # An inherited PYTHONPATH can expose the build's egg-info in the source tree, which pip reads as this wheel installed
    environment.pop("PYTHONPATH", None)
    result = subprocess.run([str(python_executable), "-m", "pip", "install", "--no-deps", "--no-index", str(wheel)], env=environment, check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    console_executable = environment_directory / ("Scripts/instagram_monitor.exe" if os.name == "nt" else "bin/instagram_monitor")
    assert console_executable.is_file(), result.stdout + result.stderr
    return python_executable, console_executable


# Installs the built wheel once for the installed-CLI tests
@pytest.fixture(scope="module")
def installed_package(package_test_directory: Path, built_wheel: Path, recording_index: tuple[str, list]) -> tuple[Path, Path]:
    return install_wheel(package_test_directory / "venv", built_wheel, recording_index[0], package_test_directory / "pip-cache")


# Runs the installed console command from outside the source tree
def run_installed_console(package_test_directory: Path, installed_package: tuple[Path, Path], *arguments: str) -> subprocess.CompletedProcess[str]:
    _python_executable, console_executable = installed_package
    working_directory = package_test_directory / "working"
    working_directory.mkdir(exist_ok=True)
    environment = installed_environment(installed_package)
    return subprocess.run([str(console_executable), *arguments], cwd=working_directory, env=environment, check=False, capture_output=True, text=True)


# Builds an import path that prefers the tested wheel while reusing installed dependencies
def installed_environment(installed_package: tuple[Path, Path]) -> dict[str, str]:
    python_executable, _console_executable = installed_package
    environment_directory = python_executable.parent.parent
    package_directory = environment_directory / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join([str(package_directory), *site.getsitepackages()])
    return environment


# Verifies the wheel carries its console entry point and runtime assets
def test_wheel_contains_entry_point_and_runtime_assets(built_wheel: Path):
    with zipfile.ZipFile(built_wheel) as wheel_archive:
        names = wheel_archive.namelist()
        entry_points_name = next(name for name in names if name.endswith(".dist-info/entry_points.txt"))
        entry_points = wheel_archive.read(entry_points_name).decode("utf-8")
    assert "instagram_monitor.py" in names
    assert any(name.endswith("instagram_monitor_data/templates/index.html") for name in names)
    assert any(name.endswith("instagram_monitor_data/instagram_profile_pic_empty.jpg") for name in names)
    assert "instagram_monitor = instagram_monitor:main" in entry_points


# Installs the wheel without consulting a package index, which keeps the suite offline
def test_installing_the_wheel_consults_no_index(installed_package: tuple[Path, Path], recording_index: tuple[str, list]):
    assert recording_index[1] == []


# The source tree on the caller's PYTHONPATH, as PYTHONPATH=. pytest sets it
def test_installing_the_wheel_ignores_the_callers_python_path(package_test_directory: Path, built_wheel: Path, recording_index: tuple[str, list], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PYTHONPATH", str(PROJECT_ROOT))
    _python_executable, console_executable = install_wheel(package_test_directory / "python-path-venv", built_wheel, recording_index[0], package_test_directory / "pip-cache")
    assert console_executable.is_file()


# Verifies the installed console exposes version and complete argument help
def test_installed_console_version_and_help(package_test_directory: Path, installed_package: tuple[Path, Path]):
    python_executable, _console_executable = installed_package
    environment = installed_environment(installed_package)
    import_result = subprocess.run([str(python_executable), "-c", "import instagram_monitor; print(instagram_monitor.__file__)"], cwd=package_test_directory, env=environment, check=False, capture_output=True, text=True)
    version_result = run_installed_console(package_test_directory, installed_package, "--version")
    help_result = run_installed_console(package_test_directory, installed_package, "--help")
    assert import_result.returncode == 0, import_result.stdout + import_result.stderr
    assert str(package_test_directory / "venv") in import_result.stdout
    assert version_result.returncode == 0
    assert re.search(r"^instagram_monitor(?:\.py)? v\d", version_result.stdout)
    assert help_result.returncode == 0
    for option in ("--setup", "--doctor", "--generate-config", "--set-webhook-url", "--web-dashboard", "--webhook-provider"):
        assert option in help_result.stdout


# Verifies the installed console can generate a valid portable configuration file
def test_installed_console_generates_valid_config(package_test_directory: Path, installed_package: tuple[Path, Path]):
    destination = package_test_directory / "working" / "generated.conf"
    result = run_installed_console(package_test_directory, installed_package, "--generate-config", str(destination))
    assert result.returncode == 0, result.stdout + result.stderr
    generated = destination.read_text(encoding="utf-8")
    compile(generated, str(destination), "exec")
    assert "TARGET_USERNAMES" in generated
    assert "INSTA_CHECK_INTERVAL" in generated


class TestWorkflowSupplyChain:
    # The runtime image drops its unused installer and build packages after application dependencies are installed
    def test_runtime_image_removes_install_time_packages(self):
        dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert "pip uninstall --yes msgpack setuptools pip" in dockerfile

    # Every third-party action is pinned to a commit, so a moved tag cannot change what runs with our secrets
    def test_actions_are_pinned_to_commit_shas(self):
        unpinned = []
        for workflow in sorted((PROJECT_ROOT / ".github" / "workflows").glob("*.yml")):
            for match in re.finditer(r"uses:\s*(\S+)", workflow.read_text(encoding="utf-8")):
                reference = match.group(1)
                if reference.startswith("./"):
                    continue
                action, _, ref = reference.partition("@")
                if not re.fullmatch(r"[0-9a-f]{40}", ref):
                    unpinned.append(f"{workflow.name}: {reference}")
        assert unpinned == []

    # Each pin records the human-readable version so updates stay reviewable
    def test_pinned_actions_carry_a_version_comment(self):
        missing = []
        for workflow in sorted((PROJECT_ROOT / ".github" / "workflows").glob("*.yml")):
            for line in workflow.read_text(encoding="utf-8").splitlines():
                if "uses:" in line and "@" in line and "./" not in line and not re.search(r"#\s*v?\d", line):
                    missing.append(f"{workflow.name}: {line.strip()}")
        assert missing == []

    # Event and input values never reach a shell directly, which would allow script injection
    def test_run_steps_do_not_interpolate_event_values(self):
        offenders = []
        for workflow in sorted((PROJECT_ROOT / ".github" / "workflows").glob("*.yml")):
            for block in re.findall(r"run: \|(.*?)(?=\n      [-a-zA-Z]|\Z)", workflow.read_text(encoding="utf-8"), re.S):
                for line in block.splitlines():
                    if "${{" in line:
                        offenders.append(f"{workflow.name}: {line.strip()}")
        assert offenders == []


class TestVersionConsistency:
    # The module, its docstring and the package metadata must agree, since only one of them reaches a user
    def test_declared_versions_match(self, im_module):
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        packaged = re.search(r'^version = "([^"]+)"', pyproject, re.M)
        docstring = re.search(r"^v(\d+\.\d+(?:\.\d+)?)\s*$", im_module.__doc__ or "", re.M)

        assert packaged is not None and docstring is not None
        assert im_module.VERSION == packaged.group(1) == docstring.group(1)

    # The citation tracks the newest dated release notes section, not the version under development
    def test_citation_tracks_the_newest_released_version(self):
        notes = (PROJECT_ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        citation = (PROJECT_ROOT / "CITATION.cff").read_text(encoding="utf-8")
        released = re.search(r"^# Changes in ([\d.]+) \((\d{1,2} \w{3} \d{4})\)", notes, re.M)
        cited_version = re.search(r'^version: "([^"]+)"', citation, re.M)
        cited_date = re.search(r"^date-released: (\d{4}-\d{2}-\d{2})", citation, re.M)

        assert released is not None and cited_version is not None and cited_date is not None
        assert cited_version.group(1) == released.group(1)
        assert cited_date.group(1) == datetime.strptime(released.group(2), "%d %b %Y").strftime("%Y-%m-%d")

    # Release notes must describe the version the code actually declares, or the notes ship ahead of the code
    def test_release_notes_lead_with_the_declared_version(self, im_module):
        notes = (PROJECT_ROOT / "RELEASE_NOTES.md").read_text(encoding="utf-8")
        newest = re.search(r"^# Changes in ([\d.]+)", notes, re.M)

        assert newest is not None
        assert newest.group(1) == im_module.VERSION


# Verifies both documented install paths pull the same libraries, since only the wheel carries the packaging metadata
def test_the_requirements_file_matches_the_packaged_dependencies():
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")

    declared = re.search(r"^dependencies = \[(.*?)^\]", pyproject, re.S | re.M)
    assert declared is not None
    packaged = {name.casefold().replace("_", "-") for name in re.findall(r'"([A-Za-z0-9_.-]+)', declared.group(1))}
    listed = {match.group(0).casefold().replace("_", "-") for line in requirements.splitlines() if line.strip() and not line.lstrip().startswith("#") if (match := re.match(r"[A-Za-z0-9_.-]+", line))}

    assert listed == packaged
    # The marker keeps Linux and macOS installs from pulling a library only the classic Command Prompt needs
    assert 'colorama; platform_system == "Windows"' in requirements


# Verifies both install paths stay below the curl_cffi release that stopped using the system resolver
def test_both_install_paths_cap_curl_cffi_below_its_own_resolver(im_module):
    cap = re.escape("<" + ".".join(str(part) for part in im_module.CURL_CFFI_OWN_RESOLVER_VERSION))
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")

    assert re.search(rf'^  "curl_cffi[^"]*{cap}",$', pyproject, re.M)
    assert re.search(rf"^curl_cffi{cap}$", requirements, re.M)


# Verifies the minimum supported Python version is declared once and matches the packaging metadata
def test_the_minimum_python_version_is_declared_once(im_module):
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert im_module.MINIMUM_PYTHON_VERSION_TEXT == ".".join(str(part) for part in im_module.MINIMUM_PYTHON_VERSION)
    assert f'requires-python = ">={im_module.MINIMUM_PYTHON_VERSION_TEXT}"' in pyproject
    assert f"Programming Language :: Python :: {im_module.MINIMUM_PYTHON_VERSION_TEXT}" in pyproject
    classifiers = re.findall(r"Programming Language :: Python :: (\d+\.\d+)", pyproject)
    assert min(tuple(int(part) for part in version.split(".")) for version in classifiers) == im_module.MINIMUM_PYTHON_VERSION


# Verifies CI tests every Python version the package declares
def test_ci_covers_every_declared_python_version():
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    workflow = yaml.safe_load((PROJECT_ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))

    declared = re.findall(r"Programming Language :: Python :: (\d+\.\d+)", pyproject)
    assert set(workflow["jobs"]["test"]["strategy"]["matrix"]["python-version"]) == set(declared)


# Verifies published rebuilds refresh package updates even when the source is unchanged
def test_published_images_do_not_reuse_package_update_layers():
    publishers = []
    for workflow in (PROJECT_ROOT / ".github" / "workflows").glob("*.yml"):
        text = workflow.read_text(encoding="utf-8")
        for match in re.finditer(r"uses: docker/build-push-action@[^\n]+\n(.*?)(?=\n      -|\Z)", text, re.S):
            publishers.append(workflow.name)
            assert re.search(r"^          no-cache: true$", match.group(1), re.M), workflow.name
    assert len(publishers) == 1
