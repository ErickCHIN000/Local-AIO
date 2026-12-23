"""Export the reviewed-source candidate. Never publish or copy installed runtimes."""
from pathlib import Path
import argparse, shutil

ROOT = Path(__file__).resolve().parents[1]
FIXED = ("__init__.py", "plugin.yaml", "README.md", "LICENSE", "SECURITY.md", "CHANGELOG.md", ".gitignore",
         "dashboard/manifest.json", "dashboard/plugin_api.py", "desktop/plugin.js",
         "docs/catalog-entry.example.yaml", "docs/marketplace-review.md", "docs/install.md", "scripts/export_source.py")

def export(destination):
    destination = Path(destination).resolve()
    if destination == ROOT or destination.is_relative_to(ROOT):
        raise ValueError("Export must be outside the installed plugin")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Choose a new or empty output directory")
    files = [ROOT / name for name in FIXED]
    files += sorted((ROOT / "runtime").glob("*.py"))
    files += sorted((ROOT / "tests").glob("test_*.py"))
    for path in files:
        if not path.is_file() or path.is_symlink() or getattr(path.lstat(),"st_file_attributes",0)&0x400:
            raise ValueError("Missing or linked source file: "+str(path.relative_to(ROOT)))
        if path.stat().st_size > 4*1024*1024:
            raise ValueError("Unexpectedly large source file: "+str(path.relative_to(ROOT)))
        path.read_text(encoding="utf-8-sig")  # Reject non-source bytes.
    for path in files:
        target = destination / path.relative_to(ROOT)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,target)
    print(f"Exported {len(files)} source files to {destination}")

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("destination",type=Path)
    export(parser.parse_args().destination)
