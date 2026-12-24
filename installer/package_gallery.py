"""Compile the installer and ZIP from the same filtered gallery snapshot."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from app.gallery_package import is_package_path


def prepare_gallery(source, staging, archive):
    def ignore(folder, names):
        return [name for name in names if not is_package_path(name)
                or name in {".gitkeep", "图库信息.json"}
                or (Path(folder) / name).is_symlink()]

    shutil.copytree(source, staging, ignore=ignore)
    with ZipFile(archive, "w", ZIP_DEFLATED) as package:
        for path in sorted(staging.rglob("*")):
            relative = path.relative_to(staging).as_posix()
            if not is_package_path(relative):
                raise ValueError(f"Unexpected gallery path: {relative}")
            package.write(path, relative)


if __name__ == "__main__":
    _, iscc, version, exe, iss, target = sys.argv
    with TemporaryDirectory(dir=ROOT / "build") as tmp:
        staging = Path(tmp) / "gallery"
        archive = Path(tmp) / "gallery.zip"
        prepare_gallery(ROOT / "图库", staging, archive)
        subprocess.run([iscc, f"/DMyAppVersion={version}", f"/DMyAppExe={exe}",
                        f"/DMyGallery={staging}", iss], check=True)
        archive.replace(target)
