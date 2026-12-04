import hashlib
import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

PATH = Path(__file__).resolve().parents[1] / "release_preflight.py"
spec = importlib.util.spec_from_file_location("release_preflight", PATH)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "fixture.zip"
    with ZipFile(path, "w") as package:
        package.writestr("fixture/SKILL.md", "# Integration fixture")
    return path


def scanner(tmp_path, monkeypatch, finding, exit_code):
    path = tmp_path / "scanner.py"
    level = finding["severity"]
    report = {"verdict": level, "fails": int(level == "FAIL"), "warns": int(level == "WARN"),
              "results": [finding]}
    path.write_text("from pathlib import Path\nimport sys\n"
                    "assert (Path(sys.argv[1]) / 'SKILL.md').read_text() == '# Integration fixture'\n"
                    f"print({json.dumps(report)!r})\nsys.exit({exit_code})\n")
    monkeypatch.setattr(gate, "SCANNER_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_only_reviewed_warning_for_exact_bytes_can_pass(archive, tmp_path, monkeypatch):
    finding = {"severity": "WARN", "check": "fixture", "detail": "Read the documented host"}
    script = scanner(tmp_path, monkeypatch, finding, 0)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    reviews = {digest: [{**finding, "reason": "Fixture explanation"}]}
    report = gate.verify(archive, script, reviews)
    assert report["warnings"][0]["disposition"] == "Fixture explanation"
    with ZipFile(archive, "a") as package:
        package.writestr("fixture/README.md", "An updated package.")
    with pytest.raises(ValueError, match="Review warning"):
        gate.verify(archive, script, reviews)


def test_hard_failure_and_scanner_drift_are_blocked(archive, tmp_path, monkeypatch):
    finding = {"severity": "FAIL", "check": "frontmatter", "detail": "Missing metadata"}
    script = scanner(tmp_path, monkeypatch, finding, 1)
    with pytest.raises(ValueError, match="frontmatter"):
        gate.verify(archive, script, {})
    script.write_text("raise RuntimeError('unreviewed scanner')")
    with pytest.raises(ValueError, match="Scanner has changed"):
        gate.verify(archive, script, {})


def test_second_skill_in_zip_is_rejected(archive, tmp_path):
    with ZipFile(archive, "a") as package:
        package.writestr("second/SKILL.md", "# Other")
    with pytest.raises(ValueError, match="one SKILL.md"):
        gate.unpack_candidate(archive.read_bytes(), tmp_path / "staging")
