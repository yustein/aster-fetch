"""Check one candidate ZIP with the release-reviewed Agensi Skill Preflight scanner."""

import argparse
import hashlib
import io
import json
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

SCANNER_SHA256 = "28210afd1ebbffed9485af62079d9cb388dd02040a61f659d9de7a9c98fa8077"
REVIEWS = Path(__file__).with_name("preflight_reviews.json")
MAX_PACKAGE_BYTES = 32 * 1024 * 1024


def unpack_candidate(data, destination):
    """Stage regular files from one skill under its own temporary directory."""
    files = set()
    with ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 1000 or sum(m.file_size for m in members) > MAX_PACKAGE_BYTES:
            raise ValueError("Skill ZIP exceeds the release scan limit")
        for member in members:
            path = PurePosixPath(member.filename)
            kind = stat.S_IFMT(member.external_attr >> 16)
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or "\\" in member.filename or ":" in member.filename
                    or kind not in {0, stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Unsupported ZIP entry")
            if member.is_dir():
                continue
            if path in files or kind == stat.S_IFDIR:
                raise ValueError("Conflicting ZIP entries")
            files.add(path)
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
    manifests = [p for p in files if p.name == "SKILL.md"]
    if len(manifests) != 1:
        raise ValueError("Expected one SKILL.md in the ZIP")
    root = manifests[0].parent
    if any(not path.is_relative_to(root) for path in files):
        raise ValueError("Files outside the skill directory")
    return destination / root


def verify(archive, scanner, reviews):
    with archive.open("rb") as source:
        data = source.read(MAX_PACKAGE_BYTES + 1)
    if len(data) > MAX_PACKAGE_BYTES:
        raise ValueError("Skill ZIP exceeds the release scan limit")
    scanner_bytes = scanner.read_bytes()
    if hashlib.sha256(scanner_bytes).hexdigest() != SCANNER_SHA256:
        raise ValueError("Scanner has changed. Review the Agensi version before updating the pin.")
    digest = hashlib.sha256(data).hexdigest()
    with TemporaryDirectory(prefix="aster-skill-preflight-") as directory:
        staging = Path(directory)
        script = staging / "preflight.py"
        script.write_bytes(scanner_bytes)
        root = unpack_candidate(data, staging / "package")
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(script), str(root), "--json"],
            cwd=staging, env={}, capture_output=True, text=True, timeout=60, check=False,
        )
        if result.returncode not in {0, 1}:
            raise ValueError(f"Skill Preflight exited {result.returncode}")
        report = json.loads(result.stdout)
    findings = report["results"]
    warnings = [r for r in findings if r["severity"] == "WARN"]
    if (result.returncode or report["fails"] != 0 or report["warns"] != len(warnings)
            or report["verdict"] != ("WARN" if warnings else "PASS")
            or not findings or any(r["severity"] not in {"PASS", "WARN"} for r in findings)):
        checks = sorted({r["check"] for r in findings if r["severity"] == "FAIL"})
        raise ValueError(f"Skill Preflight did not pass: {', '.join(checks) or 'invalid report'}")
    approved = {(r["check"], r["detail"]): r["reason"].strip() for r in reviews.get(digest, [])}
    for warning in warnings:
        reason = approved.get((warning["check"], warning["detail"]))
        if not reason:
            raise ValueError(f"Review warning for {archive.name} ({digest}): {warning['detail']}")
        warning["disposition"] = reason
    return {"archive": archive.name, "sha256": digest, "scanner_sha256": SCANNER_SHA256,
            "failures": 0, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--preflight", required=True, type=Path, help="Temporary Agensi scanner")
    parser.add_argument("--reviews", type=Path, default=REVIEWS, help="Reviewed warning dispositions")
    args = parser.parse_args()
    report = verify(args.archive, args.preflight, json.loads(args.reviews.read_text()))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
