"""Distribute shared resources and build both offline MoviePilot archives."""

from pathlib import Path
from shutil import copy2, copytree, rmtree
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
NAME = "releasegroupsitebinding"
V2 = ROOT / "plugins" / NAME
V3 = ROOT / "plugins.v3" / NAME


def package(folder):
    files = [*folder.glob("*.py"), folder / "catalog.json", *(folder / "dist/assets").glob("*")]
    with ZipFile(folder.with_suffix(".zip"), "w") as archive:
        for path in sorted(files):
            if path.suffix not in {".py", ".json", ".js", ".css"}:
                continue
            info = ZipInfo(path.relative_to(folder.parent).as_posix())
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    for name in ("rules.py", "catalog.json"):
        copy2(V2 / name, V3 / name)
    assets = V3 / "dist/assets"
    if assets.exists():
        rmtree(assets)
    copytree(V2 / "dist/assets", assets)
    for target in (V2, V3):
        package(target)
