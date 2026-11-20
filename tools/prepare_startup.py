"""Prepare the source distribution before run.bat replaces its running backend."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "build/cp-startup"
STAMP = STATE_DIR / "state.json"
PYTHON = ROOT / ".venv/Scripts/python.exe"
DIST = ROOT / "dist"


@contextmanager
def preparation_lock():
    import msvcrt

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / "prepare.lock").open("a+b") as lock:
        lock.seek(0)
        deadline = time.monotonic() + 600
        while True:
            try:
                # Windows byte-range locks may extend beyond end of file.
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timed out waiting for another startup preparation.") from exc
                time.sleep(0.1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_hash(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(256 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def inventory(directory):
    return {p.relative_to(directory).as_posix(): file_hash(p)
            for p in directory.rglob("*") if p.is_file()}


def fingerprint(paths):
    return digest({p.relative_to(ROOT).as_posix(): file_hash(p) for p in paths if p.is_file()})


def inputs(npm):
    node_inputs = fingerprint([ROOT / name for name in ("package.json", "package-lock.json", ".npmrc")])
    build_files = [ROOT / name for name in (
        "index.html", "tools/prepare_startup.py", "tools/check_ui_reuse.mjs", "tools/ui-specialized-owners.json",
        ".env", ".env.local", ".env.production", ".env.production.local",
    )]
    for pattern in ("vite.config.*", "postcss.config.*", "tsconfig*.json", "jsconfig*.json"):
        build_files.extend(ROOT.glob(pattern))
    for name in ("src", "public", "static"):
        build_files.extend(p for p in (ROOT / name).rglob("*") if p.is_file())
    build_env = {k: v for k, v in os.environ.items() if k.startswith("VITE_") or k == "NODE_ENV"}
    # Include the actual venv and its base runtime. A relocated or replaced
    # interpreter must run pip once even when requirements.txt is identical.
    python_key = digest([str(PYTHON), sys.version, str(sys.base_prefix),
                         fingerprint([PYTHON, ROOT / ".venv/pyvenv.cfg", ROOT / "requirements.txt"])])
    node = shutil.which("node.exe")
    node_stat = Path(node).stat() if node else None
    install_env = {k: os.environ.get(k) for k in ("NODE_ENV", "NPM_CONFIG_OMIT", "NPM_CONFIG_INCLUDE")}
    node_key = digest([node_inputs, npm, file_hash(Path(npm)), node, install_env,
                       [node_stat.st_size, node_stat.st_mtime_ns] if node_stat else None])
    return python_key, node_key, digest([node_key, fingerprint(build_files), build_env])


def python_installation():
    return fingerprint((ROOT / ".venv/Lib/site-packages").glob("*.dist-info/METADATA"))


def node_installation():
    modules = ROOT / "node_modules"
    installed = modules / ".package-lock.json"
    if not installed.is_file() or not (modules / ".bin/vite.cmd").is_file():
        return None
    try:
        packages = json.loads(installed.read_bytes())["packages"]
        required = json.loads((ROOT / "package.json").read_bytes())
        direct = required.get("dependencies", {})
        names = set(packages) | {"node_modules/" + name for name in direct}
        # npm's installed lock contains the platform-specific packages that it
        # actually installed (the project lock also lists other platforms).
        metadata = [ROOT / name / "package.json" for name in names if name]
        if not all(p.is_file() for p in metadata):
            return None
        return fingerprint([installed, *metadata])
    except (KeyError, TypeError, ValueError):
        return None


def run(args):
    print("Running", subprocess.list2cmdline([str(arg) for arg in args]), flush=True)
    subprocess.run(args, check=True, cwd=ROOT)


def validate_build(directory):
    outputs = inventory(directory)
    manifest_path = ".vite/manifest.json"
    if "index.html" not in outputs or manifest_path not in outputs:
        raise RuntimeError("Build did not produce index.html and a Vite manifest.")
    manifest = json.loads((directory / manifest_path).read_bytes())
    if not manifest.get("index.html", {}).get("isEntry"):
        raise RuntimeError("Build manifest is missing its index.html entry.")
    for chunk in manifest.values():
        files = [chunk["file"], *chunk.get("css", []), *chunk.get("assets", [])]
        imports = [*chunk.get("imports", []), *chunk.get("dynamicImports", [])]
        if any(name not in outputs for name in files) or any(key not in manifest for key in imports):
            raise RuntimeError("Build manifest references a missing output or chunk.")
    return outputs


def place_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        # A public file can replace an earlier directory. Its obsolete files
        # have already been saved and removed, so only remove empty folders.
        for folder in sorted(target.rglob("*"), reverse=True):
            if folder.is_dir():
                folder.rmdir()
        target.rmdir()
    os.replace(source, target)


def publish(directory, outputs, pending):
    # Vite's chunks are hash-named, but public files can have stable names.
    # Back up overwritten and obsolete files before touching the running app.
    current = inventory(DIST)
    changed = [name for name in outputs if current.get(name) != outputs[name]]
    obsolete = current.keys() - outputs.keys()
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as backup_dir:
        backup = Path(backup_dir)
        for name in set(changed).intersection(current) | obsolete:
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(DIST / name, saved)
        # Resolve file/directory shape changes before creating new parents.
        conflicts = {old for old in obsolete if any(
            old.startswith(new + "/") or new.startswith(old + "/") for new in changed)}
        applied = []
        try:
            for name in conflicts:
                (DIST / name).unlink()
                applied.append(name)
            # Make the new entry point visible only after all its chunks exist.
            for name in sorted(changed, key=lambda name: name == "index.html"):
                place_file(directory / name, DIST / name)
                applied.append(name)
            for name in obsolete - conflicts:
                (DIST / name).unlink()
                applied.append(name)
            os.replace(pending, STAMP)
        except (OSError, KeyboardInterrupt):
            for name in reversed(applied):
                if name in current:
                    place_file(backup / name, DIST / name)
                else:
                    (DIST / name).unlink()
            raise


def prepare():
    npm = shutil.which("npm.cmd")
    if not npm:
        raise RuntimeError("Node.js 18+ with npm is required to prepare the React frontend.")
    try:
        old = json.loads(STAMP.read_bytes())
    except (FileNotFoundError, ValueError):
        old = {}
    if not isinstance(old, dict) or old.get("version") != 1:
        old = {}

    for attempt in range(2):
        start = inputs(npm)
        python_key, node_key, build_key = start
        py_installed = python_installation()
        js_installed = node_installation()
        pip_needed = old.get("python") != [python_key, py_installed]
        npm_needed = not js_installed or old.get("node") != [node_key, js_installed]
        build_needed = (npm_needed or old.get("build") != build_key
                        or old.get("outputs") != digest(inventory(DIST)))
        if not (pip_needed or build_needed):
            print("Dependencies and compiled frontend are current.")
            return

        # An interrupted installer can leave a partial installation. Invalidate
        # the old success record before running anything that changes it.
        STAMP.unlink(missing_ok=True)
        if pip_needed:
            run([PYTHON, "-m", "pip", "install", "-r", "requirements.txt"])
            py_installed = python_installation()
        if npm_needed:
            run([npm, "install"])
            js_installed = node_installation()
            if not js_installed:
                raise RuntimeError("npm install did not produce a usable frontend installation.")

        with tempfile.TemporaryDirectory(dir=STATE_DIR) as scratch:
            staged = Path(scratch)
            if build_needed:
                run([npm, "run", "build", "--", "--outDir",
                     staged.relative_to(ROOT).as_posix(), "--manifest"])
                outputs = validate_build(staged)
            if inputs(npm) != start:
                if attempt:
                    raise RuntimeError("Startup inputs changed during both attempts. Retry when edits finish.")
                print("Startup inputs changed during preparation. Retrying once.")
                old = {}
                continue
            if build_needed:
                output_key = digest(outputs)
            else:
                output_key = old["outputs"]
            state = {"version": 1, "python": [python_key, py_installed],
                     "node": [node_key, js_installed], "build": build_key, "outputs": output_key}
            pending = STATE_DIR / "state.pending"
            pending.write_text(json.dumps(state), encoding="utf-8")
            if build_needed:
                publish(staged, outputs, pending)
            else:
                os.replace(pending, STAMP)
            print("Startup preparation complete.")
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ensure-venv", action="store_true")
    args = parser.parse_args()
    try:
        with preparation_lock():
            if args.ensure_venv:
                if not PYTHON.is_file() or not (ROOT / ".venv/Lib/site-packages/pip/__main__.py").is_file():
                    run([sys.executable, "-m", "venv", ".venv"])
            else:
                prepare()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Cinema Paradiso startup preparation failed: {exc}", file=sys.stderr)
        sys.exit(1)
