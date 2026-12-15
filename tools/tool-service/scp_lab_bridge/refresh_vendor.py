"""Copy the SCP-Lab runtime and the three platform adapters from the SCP-Lab kit into vendor/.

    python refresh_vendor.py <path to the scp-lab kit root>

The kit is the folder with pyproject.toml, src/scp_lab and the *-platform folders. Only what the FounDryClaw
device tools load is copied: six core modules (no OT-2 code, no model catalog), the three adapter packages
(no tests, no caches, no *.local / *.bak files) and each platform's lab-devices/*.json without the connection fields
gateway_host, gateway_port and gateway_username: the tools never connect through the kit's gateway, and those fields
name the FounDryClaw server's public SSH endpoint, which must not land in a public repository. Nothing secret is copied:
the *.local files are skipped by name. VENDOR_MANIFEST.json records every copied file with its SHA-256 (computed on
the text with LF line endings, so it holds on any checkout) so drift is easy to see.
"""
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE_MODULES = ("__init__.py", "backend.py", "device_config.py", "execution_models.py", "runtime.py", "schema_metadata.py")
ADAPTERS = (  # (kit folder, package, key used for devices/<key>/)
    ("xmartchem-platform", "xmartchem_backend", "xmartchem"),
    ("oasis-platform", "oasis_backend", "oasis"),
    ("ibiofoundry-platform", "ibiofoundry_backend", "ib"),
)
UNUSED_CONNECTION_KEYS = ("gateway_host", "gateway_port", "gateway_username")
SKIP_NAMES = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIXES = (".pyc", ".local")


def skipped(path: Path) -> bool:
    name = path.name
    return name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES) or ".bak" in name or name.endswith(".local.json")


def scrub_device_config(source: Path, target: Path):
    """Write the device config with the gateway_* connection fields removed (LF line endings, key order kept)."""
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    connection = data.get("connection")
    if isinstance(connection, dict):
        for key in UNUSED_CONNECTION_KEYS:
            connection.pop(key, None)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def build_manifest(version: str, copied_at: str) -> dict:
    files = {}
    for root in (HERE / "vendor", HERE / "devices"):
        for item in sorted(root.rglob("*")):
            if item.is_file():
                files[item.relative_to(HERE).as_posix()] = file_hash(item)
    return {"source": "SCP-Lab kit", "scp_lab_version": version, "copied_at": copied_at, "file_count": len(files), "files": files}


def copy_tree(source: Path, destination: Path):
    for item in sorted(source.rglob("*")):
        relative = item.relative_to(source)
        if any(skipped(Path(part)) for part in relative.parts):
            continue
        target = destination / relative
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    kit = Path(sys.argv[1]).resolve()
    if not (kit / "pyproject.toml").is_file() or not (kit / "src" / "scp_lab").is_dir():
        raise SystemExit(f"Not an SCP-Lab kit root: {kit}")
    vendor, devices = HERE / "vendor", HERE / "devices"
    for folder in (vendor, devices):
        if folder.exists():
            shutil.rmtree(folder)
    (vendor / "scp_lab").mkdir(parents=True)
    for name in CORE_MODULES:
        shutil.copyfile(kit / "src" / "scp_lab" / name, vendor / "scp_lab" / name)
    for platform, package, key in ADAPTERS:
        copy_tree(kit / platform / package, vendor / package)
        target = devices / key
        target.mkdir(parents=True)
        for config in sorted((kit / platform / "lab-devices").glob("*.json")):
            scrub_device_config(config, target / config.name)
    version = ""
    for line in (kit / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.startswith("version"):
            version = line.split("=", 1)[1].strip().strip('"')
            break
    manifest = build_manifest(version, datetime.now(timezone.utc).isoformat())
    files = manifest["files"]
    (HERE / "VENDOR_MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"copied {len(files)} files from {kit}")


if __name__ == "__main__":
    main()
