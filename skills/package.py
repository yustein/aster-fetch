"""Build deterministic ZIP files from committed optional skill sources."""

import argparse
import re
from pathlib import Path
from subprocess import check_output
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SKILLS_DIR = Path(__file__).resolve().parent


def package(folder, output):
    tracked = check_output(
        ["git", "ls-files", "-z", "--", f"skills/{folder.name}"],
        cwd=SKILLS_DIR.parent,
    ).decode().rstrip("\0").split("\0")
    entries = [SKILLS_DIR.parent / item for item in tracked]
    frontmatter = (folder / "SKILL.md").read_text().split("---", 2)[1]
    assert f"\nname: {folder.name}\n" in frontmatter
    assert re.search(r"\ndescription: .+\n", frontmatter)
    version = re.search(r'\n  version: "(\d+\.\d+\.\d+)"\n', frontmatter).group(1)
    assert folder / "SKILL.md" in entries and folder / "LICENSE" in entries
    archive = output / f"{folder.name}-{version}.zip"
    with ZipFile(archive, "w") as target:
        for entry in entries:
            assert entry.is_file() and not entry.is_symlink()
            assert entry.name in {"SKILL.md", "LICENSE"} or entry.suffix == ".py"
            member = ZipInfo(entry.relative_to(SKILLS_DIR).as_posix())
            member.external_attr = 0o100644 << 16
            target.writestr(member, entry.read_bytes(), compress_type=ZIP_DEFLATED)
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for name in ("amazon-offer-check", "amazon-author-catalogue"):
        print(package(SKILLS_DIR / name, args.output))


if __name__ == "__main__":
    main()
