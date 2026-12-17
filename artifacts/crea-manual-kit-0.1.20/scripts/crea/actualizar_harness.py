"""Preparar una base local para futuras historias sin escribir en el checkout."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess

PRODUCT = {"notebooks_databricks", "jobs_databricks"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def git(root, *args, data=None):
    process = subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull, *args],
        cwd=root, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"})
    require(process.returncode == 0, "GIT_FAILED " + args[0])
    return process.stdout


def tracked_ref(root, remote, branch):
    expected = f"refs/remotes/{remote}/{branch}"
    refs = git(root, "for-each-ref", "--format=%(refname)", "refs/remotes/").decode().splitlines()
    matches = [ref for ref in refs if ref.casefold() == expected.casefold()]
    require(len(matches) == 1, "REMOTE_REF_MISSING_OR_AMBIGUOUS " + expected)
    return matches[0]


def entries(root, sha, recursive=False):
    flags = ["-r"] if recursive else []
    result = {}
    for row in git(root, "ls-tree", "-z", *flags, sha).split(b"\0"):
        if row:
            info, name = row.split(b"\t", 1)
            result[name.decode()] = info
    return result


def verify_kit(root, sha):
    manifest = json.loads(git(root, "show", sha + ":kit-manifest.json"))
    files = {item["path"]: item for item in manifest["files"]}
    tree = entries(root, sha, True)
    require(manifest["kit"] == "crea-manual-kit" and len(files) == len(manifest["files"])
            and set(tree) == set(files) | {"kit-manifest.json"}
            and "kit-manifest.json" not in files and "docs/proyecto.json" in files,
            "MANIFEST_INCOMPLETE")
    for path, info in tree.items():
        first = path.split("/")[0].casefold()
        require(first not in PRODUCT | {".crea", ".databricks", ".databrickscfg", ".venv"}
                and not first.startswith(".env") and "\\" not in path
                and info.startswith((b"100644 blob ", b"100755 blob ")), "UNSAFE_SETUP_PATH " + path)
    # Leer los blobs Git en un solo proceso, sin filtros de checkout ni finales de línea locales.
    ids = [tree[name].split()[-1] for name in files]
    stream = io.BytesIO(git(root, "cat-file", "--batch", data=b"\n".join(ids) + b"\n"))
    for oid, (name, item) in zip(ids, files.items()):
        header = stream.readline().split()
        require(header == [oid, b"blob", str(item["bytes"]).encode()], "INVALID_SIZE " + name)
        blob = stream.read(item["bytes"])
        require(stream.read(1) == b"\n" and hashlib.sha256(blob).hexdigest() == item["sha256"],
                "INVALID_HASH " + name)
    return manifest["version"]


def prepare(root, base, setup_sha, apply=False):
    git(root, "check-ref-format", "refs/heads/" + base)
    base_ref = "refs/heads/" + base

    def rev(ref):
        return git(root, "rev-parse", "--verify", ref + "^{commit}").decode().strip()

    original = rev(base_ref)
    config = json.loads(git(root, "show", original + ":docs/proyecto.json"))
    delivery = config["delivery"]
    require(delivery.get("setup_branch"), "SETUP_BRANCH_REQUIRED")
    remote = delivery.get("remote", "origin")
    url = config["project"]["repository"]["url"]
    require(git(root, "remote", "get-url", "--all", remote).decode().splitlines() == [url],
            "REMOTE_MISMATCH")
    setup_ref = tracked_ref(root, remote, delivery["setup_branch"])
    product_ref = tracked_ref(root, remote, config["project"]["base_branch"])
    setup = rev(setup_ref)
    require(setup == setup_sha, "SETUP_MOVED")
    version = verify_kit(root, setup)
    new = json.loads(git(root, "show", setup + ":docs/proyecto.json"))
    require(new["project"]["repository"]["url"] == url
            and new["project"]["base_branch"] == config["project"]["base_branch"]
            and new["delivery"]["setup_branch"] == delivery["setup_branch"]
            and new["delivery"].get("remote", "origin") == remote, "PROJECT_CHANGED")
    product = rev(product_ref)
    git(root, "merge-base", "--is-ancestor", product, original)
    previous = git(root, "merge-base", "--all", original, setup).decode().splitlines()
    require(len(previous) == 1 and previous[0] != product, "INVALID_INTEGRATION")
    old = entries(root, original)
    source = entries(root, product)
    combined = entries(root, setup)
    for name in PRODUCT:
        require(source.get(name, b"").startswith(b"040000 tree ") and old.get(name) == source[name],
                "PRODUCT_MISMATCH " + name)
        combined[name] = source[name]

    name = f"codex/medallion-base-{product[:12]}-{setup[:12]}"
    ref = "refs/heads/" + name
    result = dict(status="preview", version=version, previous_base=original,
                  previous_setup=previous[0], product=product, setup=setup, branch=name)
    found = git(root, "for-each-ref", "--format=%(refname)", ref).decode().splitlines()
    if found:
        candidate = rev(ref)
        parents = git(root, "show", "-s", "--format=%P", candidate).decode().split()
        require(parents == [product, setup] and entries(root, candidate) == combined,
                "EXISTING_BRANCH_CHANGED")
        return dict(result, status="ready", combined=candidate)
    if not apply:
        return result

    # Construir objetos directamente. El índice, HEAD y las ramas existentes quedan intactos.
    rows = [info + b"\t" + path.encode() + b"\0" for path, info in combined.items()]
    tree = git(root, "mktree", "-z", data=b"".join(rows)).decode().strip()
    candidate = git(root, "commit-tree", tree, "-p", product, "-p", setup,
                    "-m", "MEDALLION: preparar base local con setup " + setup).decode().strip()
    require(entries(root, candidate) == combined, "COMBINED_TREE_MISMATCH")
    transaction = (f"verify {base_ref} {original}\nverify {product_ref} {product}\n"
                   f"verify {setup_ref} {setup}\ncreate {ref} {candidate}\n")
    git(root, "update-ref", "--stdin", data=transaction.encode())
    return dict(result, status="prepared", combined=candidate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True, help="Rama local integrada anterior")
    parser.add_argument("--setup-sha", required=True, help="SHA completo verificado de Setup")
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    try:
        report = prepare(args.repo, args.base, args.setup_sha, args.prepare)
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}))
        return 4
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
