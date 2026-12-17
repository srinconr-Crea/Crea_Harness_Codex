"""Verify the published kit and optionally run its tests in isolation."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from package_manual_0120 import KIT, OUTPUT, baseline, read, sources, structural, verify_zip


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests", action="store_true")
    args = parser.parse_args()
    count = baseline()
    names = sources()
    checksum = verify_zip(OUTPUT, names)
    if OUTPUT.with_suffix(".zip.sha256").read_text().strip() != checksum + "  " + OUTPUT.name:
        raise ValueError("CHECKSUM_MISMATCH")
    with TemporaryDirectory(prefix="crea-kit-") as folder:
        with zipfile.ZipFile(OUTPUT) as z:
            z.extractall(folder)
        root = Path(folder) / KIT.name
        report = structural(root)
        report.update(zip_sha256=checksum, zip_entries=len(names), tree_zip_equivalent=True,
                      baseline_files_verified=count, runtime="not_run", native_hooks="not_run")
        if report != read(OUTPUT.with_suffix(".zip.validation.json")):
            raise ValueError("VALIDATION_REPORT_MISMATCH")
        print(json.dumps(report), flush=True)
        if args.tests:
            subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p",
                            "no:cacheprovider", "tests/crea"], cwd=root, check=True)


if __name__ == "__main__":
    main()
