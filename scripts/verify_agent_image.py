#!/usr/bin/env python3
"""Verify built Open WebUI Agent image integrity, Python imports, pip check, and dependency alignment."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python <3.11 fallback
    tomllib = None  # type: ignore[assignment]


CONTAINER_INSPECT_SCRIPT = r"""
import hashlib
import importlib
import importlib.metadata as metadata
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

data_dir = os.environ.get("DATA_DIR")
if data_dir:
    os.makedirs(data_dir, exist_ok=True)

root = Path("/app/backend/open_webui")
manifest = {}
for path in sorted(root.rglob("*")):
    if not path.is_file():
        continue
    rel = path.relative_to(Path("/app/backend")).as_posix()
    parts = path.parts
    if "__pycache__" in parts or path.suffix in {".pyc", ".pyo"}:
        continue
    manifest[rel] = hashlib.sha256(path.read_bytes()).hexdigest()

for extra in ("start.sh", "requirements-slim.txt"):
    p = Path("/app/backend") / extra
    if p.is_file():
        manifest[extra] = hashlib.sha256(p.read_bytes()).hexdigest()

sys.path.insert(0, "/app/backend")
import_results = {}
open_webui_file = None
modules = [
    "open_webui",
    "open_webui.utils.agent_delegation",
    "open_webui.utils.agent_launcher",
    "open_webui.routers.agent_settings",
    "open_webui.routers.agent_launcher",
    "open_webui.routers.functions",
    "open_webui.routers.chats",
    "open_webui.routers.configs",
    "open_webui.utils.middleware",
    "open_webui.main",
]
for mod in modules:
    try:
        imported = importlib.import_module(mod)
        mod_file = getattr(imported, "__file__", None)
        if mod == "open_webui":
            open_webui_file = mod_file
        import_results[mod] = {"ok": True, "file": mod_file}
    except Exception as exc:
        import_results[mod] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

pip_proc = subprocess.run(
    [sys.executable, "-m", "pip", "check"],
    capture_output=True,
    text=True,
)

def norm(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")

installed = {}
for dist in metadata.distributions():
    name = dist.metadata.get("Name")
    if name:
        installed[norm(name)] = dist.version

marker_env = {
    "os_name": os.name,
    "sys_platform": sys.platform,
    "platform_machine": platform.machine(),
    "platform_python_implementation": platform.python_implementation(),
    "platform_release": platform.release(),
    "platform_system": platform.system(),
    "platform_version": platform.version(),
    "python_version": ".".join(platform.python_version_tuple()[:2]),
    "python_full_version": platform.python_version(),
    "implementation_name": sys.implementation.name,
}

print("__VERIFY_JSON_BEGIN__")
print(json.dumps({
    "manifest": manifest,
    "open_webui_file": open_webui_file,
    "imports": import_results,
    "pip_check_returncode": pip_proc.returncode,
    "pip_check_stdout": pip_proc.stdout,
    "pip_check_stderr": pip_proc.stderr,
    "installed": installed,
    "marker_env": marker_env,
}))
"""


def normalize_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def expected_backend_manifest(repo_root: Path, *, use_git: bool = True) -> dict[str, str]:
    manifest: dict[str, str] = {}
    if use_git:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "backend/open_webui", "backend/start.sh", "backend/requirements-slim.txt"],
            capture_output=True,
            text=True,
            check=True,
        )
        rel_files = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    else:
        base = repo_root / "backend"
        rel_files = [
            f"backend/{p.relative_to(base).as_posix()}"
            for p in sorted((base / "open_webui").rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in {".pyc", ".pyo"}
        ]
        for extra in ("backend/start.sh", "backend/requirements-slim.txt"):
            if (repo_root / extra).is_file():
                rel_files.append(extra)

    for rel in rel_files:
        full = repo_root / rel
        if not full.is_file():
            continue
        key = rel.removeprefix("backend/")
        manifest[key] = sha256_file(full)
    return manifest


def parse_requirements_slim(path: Path) -> dict[str, str]:
    """Parse package specs from requirements-slim.txt into {normalized_name: raw_spec}."""
    reqs: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        req_part = line.split(";", 1)[0].strip()
        match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*(.*)$", req_part)
        if not match:
            continue
        name = normalize_pkg_name(match.group(1))
        spec = match.group(2).strip()
        reqs[name] = spec
    return reqs


def _spec_satisfied(installed_version: str, spec: str) -> tuple[bool, str]:
    if not spec:
        return True, "unpinned"
    if spec.startswith("=="):
        target = spec[2:].strip()
        if target.endswith(".*"):
            prefix = target[:-1]
            return installed_version.startswith(prefix), f"expected {spec}, got {installed_version}"
        return installed_version == target, f"expected {spec}, got {installed_version}"
    try:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version

        ok = Version(installed_version) in SpecifierSet(spec)
        return ok, f"expected {spec}, got {installed_version}"
    except Exception:
        return True, f"non-exact spec {spec} (installed {installed_version})"


def cross_check_uv_lock(
    uv_lock_path: Path,
    installed: dict[str, str],
    slim_reqs: dict[str, str],
    marker_env: dict[str, str],
) -> dict[str, Any]:
    if tomllib is None or not uv_lock_path.is_file():
        return {"checked": False, "reason": "tomllib or uv.lock unavailable"}

    data = tomllib.loads(uv_lock_path.read_text(encoding="utf-8"))
    packages = data.get("package", [])
    by_name: dict[str, list[dict[str, Any]]] = {}
    for pkg in packages:
        name = normalize_pkg_name(pkg.get("name", ""))
        by_name.setdefault(name, []).append(pkg)

    root_pkgs = by_name.get("open-webui", [])
    root_runtime_deps: set[str] = set()
    root_dev_or_optional: set[str] = set()
    for root in root_pkgs:
        for dep in root.get("dependencies", []):
            dep_name = normalize_pkg_name(dep.get("name", ""))
            if dep_name:
                root_runtime_deps.add(dep_name)
        for group_deps in (root.get("optional-dependencies") or {}).values():
            for dep in group_deps:
                dep_name = normalize_pkg_name(dep.get("name", ""))
                if dep_name:
                    root_dev_or_optional.add(dep_name)
        for group_deps in (root.get("dev-dependencies") or {}).values():
            for dep in group_deps:
                dep_name = normalize_pkg_name(dep.get("name", ""))
                if dep_name:
                    root_dev_or_optional.add(dep_name)

    def marker_matches(expr: str | None) -> bool:
        if not expr:
            return True
        try:
            from packaging.markers import Marker

            return Marker(expr).evaluate(marker_env)
        except Exception:
            return True

    matched: list[str] = []
    version_deltas: list[dict[str, Any]] = []
    omitted_from_slim: list[str] = []

    for name, entries in sorted(by_name.items()):
        if name == "open-webui":
            continue
        applicable_versions = [
            e.get("version", "")
            for e in entries
            if marker_matches(e.get("marker"))
        ]
        if not applicable_versions:
            continue
        if name not in installed:
            omitted_from_slim.append(name)
            continue
        inst_ver = installed[name]
        if inst_ver in applicable_versions:
            matched.append(name)
        else:
            version_deltas.append(
                {
                    "package": name,
                    "installed": inst_ver,
                    "uv_lock": applicable_versions,
                    "requirements_slim_spec": slim_reqs.get(name),
                    "basis": (
                        "pinned in requirements-slim.txt"
                        if name in slim_reqs
                        else "transitive/base-image dependency"
                    ),
                }
            )

    return {
        "checked": True,
        "matched_count": len(matched),
        "omitted_from_slim_count": len(omitted_from_slim),
        "omitted_from_slim_sample": omitted_from_slim[:30],
        "omitted_optional_or_dev_count": len(set(omitted_from_slim) & root_dev_or_optional),
        "omitted_runtime_direct": sorted(set(omitted_from_slim) & root_runtime_deps),
        "version_deltas": version_deltas,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Docker image tag or digest to verify")
    parser.add_argument("--repo-root", default=".", help="Path to open-webui repository root")
    parser.add_argument("--working-tree", action="store_true", help="Compare against working tree instead of git index")
    parser.add_argument("--report-json", help="Optional path to write full JSON verification report")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    expected = expected_backend_manifest(repo_root, use_git=not args.working_tree)
    slim_reqs = parse_requirements_slim(repo_root / "backend/requirements-slim.txt")

    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "python3",
            "-e",
            "WEBUI_SECRET_KEY=verify-image-dummy-key-0123456789abcdef",
            "-e",
            "DATA_DIR=/tmp/owui_verify_data",
            "-e",
            "DATABASE_URL=sqlite:////tmp/owui_verify_data/verify.db",
            args.image,
            "-c",
            CONTAINER_INSPECT_SCRIPT,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(f"ERROR: container inspection failed (exit {proc.returncode}):\n{proc.stderr}", file=sys.stderr)
        return 2

    marker = "__VERIFY_JSON_BEGIN__"
    if marker not in proc.stdout:
        print(f"ERROR: missing verification JSON marker in container output:\n{proc.stdout}\n{proc.stderr}", file=sys.stderr)
        return 2
    json_payload = proc.stdout.split(marker, 1)[1].strip()
    actual_data = json.loads(json_payload)
    actual_manifest: dict[str, str] = actual_data["manifest"]

    missing = sorted(set(expected) - set(actual_manifest))
    extra = sorted(set(actual_manifest) - set(expected))
    mismatched = sorted(k for k in (set(expected) & set(actual_manifest)) if expected[k] != actual_manifest[k])

    import_failures = {
        mod: info for mod, info in actual_data["imports"].items() if not info.get("ok")
    }
    open_webui_file = actual_data.get("open_webui_file") or ""
    import_path_ok = open_webui_file.startswith("/app/backend/open_webui/")

    installed: dict[str, str] = actual_data["installed"]
    slim_missing: list[str] = []
    slim_mismatched: list[dict[str, str]] = []
    for pkg, spec in sorted(slim_reqs.items()):
        if pkg not in installed:
            slim_missing.append(pkg)
            continue
        ok, detail = _spec_satisfied(installed[pkg], spec)
        if not ok:
            slim_mismatched.append({"package": pkg, "detail": detail})

    uv_report = cross_check_uv_lock(
        repo_root / "uv.lock",
        installed,
        slim_reqs,
        actual_data["marker_env"],
    )

    report = {
        "image": args.image,
        "backend_files_expected": len(expected),
        "backend_files_actual": len(actual_manifest),
        "manifest_missing": missing,
        "manifest_extra": extra,
        "manifest_mismatched": mismatched,
        "open_webui_file": open_webui_file,
        "import_path_ok": import_path_ok,
        "import_failures": import_failures,
        "pip_check_returncode": actual_data["pip_check_returncode"],
        "pip_check_stdout": actual_data["pip_check_stdout"],
        "pip_check_stderr": actual_data["pip_check_stderr"],
        "requirements_slim_missing": slim_missing,
        "requirements_slim_mismatched": slim_mismatched,
        "uv_lock_crosscheck": uv_report,
    }

    if args.report_json:
        Path(args.report_json).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    ok = (
        not missing
        and not extra
        and not mismatched
        and import_path_ok
        and not import_failures
        and actual_data["pip_check_returncode"] == 0
        and not slim_missing
        and not slim_mismatched
    )

    print(f"Image: {args.image}")
    print(f"Backend manifest: {len(actual_manifest)}/{len(expected)} files "
          f"(missing={len(missing)}, extra={len(extra)}, mismatched={len(mismatched)})")
    print(f"Import path: {open_webui_file} (ok={import_path_ok}, failures={len(import_failures)})")
    print(f"pip check: exit={actual_data['pip_check_returncode']}")
    print(f"requirements-slim.txt: missing={len(slim_missing)}, mismatched={len(slim_mismatched)}")
    if uv_report.get("checked"):
        print(
            f"uv.lock cross-check: matched={uv_report['matched_count']}, "
            f"slim-omitted={uv_report['omitted_from_slim_count']}, "
            f"version-deltas={len(uv_report['version_deltas'])}"
        )

    if not ok:
        print(json.dumps(report, indent=2, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
