"""Build the versioned Databricks kit without modifying previous distributions."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import zipfile

from package_manual_019 import composition, file_hash, read

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.20"
KIT = ROOT / "artifacts" / f"crea-manual-kit-{VERSION}"
OUTPUT = KIT.parent / (KIT.name + ".zip")
PREVIOUS = KIT.parent / "crea-manual-kit-0.1.9.zip"
PREVIOUS_SHA = "4f8eb72d26367f074f98113267a04a4509c9298cc0f570d89cfc68995e19b00c"


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")


def baseline():
    if file_hash(PREVIOUS) != PREVIOUS_SHA:
        raise ValueError("HISTORICAL_ZIP_CHANGED")
    with zipfile.ZipFile(PREVIOUS) as z:
        for name in z.namelist():
            if (KIT.parent / name).read_bytes() != z.read(name):
                raise ValueError("HISTORICAL_FILE_CHANGED: " + name)
        return len(z.namelist())


def sources():
    if KIT.is_symlink() or KIT.is_junction() or KIT.resolve().parent != ROOT / "artifacts":
        raise ValueError("INVALID_STAGING_DIRECTORY")
    config = read(KIT / "docs/proyecto.json")
    project = config["project"]
    if (project["setup_complete"] or project["repository"]["provider"] != "unconfigured"
            or project["repository"]["url"] or config["databricks"]["enabled"]
            or any(config["databricks"].get(key) for key in
                   ("workspace_host", "warehouse_id", "profile", "catalog", "schema"))
            or read(KIT / "docs/pruebas/policy.json")["setup_complete"]):
        raise ValueError("DISTRIBUTION_ALREADY_CONFIGURED")
    groups = composition(KIT)
    return sorted(groups["client_required"] + groups["distribution_only"])


def manifest(names):
    entries = [n for n in names if n != "kit-manifest.json"]
    config_path = KIT / "docs/proyecto.json"
    config = read(config_path)
    observed = {}
    for name in entries:
        observed.setdefault(Path(name).suffix or "(sin-extension)", []).append(name)
    config["inventory"].update(
        observed_kit_version=VERSION, observed_on="2026-12-17",
        observed_kit_file_types=[dict(extension=ext, count=len(paths), examples=paths[:3])
                                 for ext, paths in sorted(observed.items())])
    write(config_path, config)
    write(KIT / "kit-manifest.json", {
        "kit": "crea-manual-kit", "version": VERSION, "created_on": "2026-12-17",
        "source_version": "0.1.9",
        "files": [dict(path=n, bytes=(KIT / n).stat().st_size, sha256=file_hash(KIT / n))
                  for n in entries]})


def structural(root):
    result = subprocess.run([sys.executable, "-B", str(root / "scripts/crea/validar-kit.py"),
                             "--root", str(root), "--original", "--manifest"],
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise ValueError(result.stdout + result.stderr)
    report = json.loads(result.stdout)
    if report["version"] != VERSION or report["setup_complete"]:
        raise ValueError("INVALID_KIT_VERSION_OR_SETUP")
    return report


def verify_zip(path, names):
    with zipfile.ZipFile(path) as z:
        if z.namelist() != [KIT.name + "/" + n for n in names]:
            raise ValueError("ZIP_INVENTORY_MISMATCH")
        for name in names:
            if z.read(KIT.name + "/" + name) != (KIT / name).read_bytes():
                raise ValueError("ZIP_CONTENT_MISMATCH: " + name)
    return file_hash(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replace-candidate", action="store_true")
    args = parser.parse_args()
    if OUTPUT.exists() and not args.replace_candidate:
        parser.error("ZIP exists, use --replace-candidate")
    count = baseline()
    names = sources()
    manifest(names)
    report = structural(KIT)
    temp = OUTPUT.with_suffix(".zip.tmp")
    with zipfile.ZipFile(temp, "x") as z:
        for name in names:
            info = zipfile.ZipInfo(KIT.name + "/" + name, (2026, 12, 17, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            z.writestr(info, (KIT / name).read_bytes(), zipfile.ZIP_DEFLATED, compresslevel=9)
    checksum = verify_zip(temp, names)
    baseline()
    temp.replace(OUTPUT)
    OUTPUT.with_suffix(".zip.sha256").write_text(
        checksum + "  " + OUTPUT.name + "\n", encoding="ascii", newline="\n")
    report.update(zip_sha256=checksum, zip_entries=len(names), tree_zip_equivalent=True,
                  baseline_files_verified=count, runtime="not_run", native_hooks="not_run")
    write(OUTPUT.with_suffix(".zip.validation.json"), report)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
