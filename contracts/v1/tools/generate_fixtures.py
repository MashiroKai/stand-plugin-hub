#!/usr/bin/env python3
"""Generate Plugin Hub v1 contract fixtures + 12 official listing drafts (T0 #5278).

Everything here is derived from the real in-repo packages (plugin.json, viewers
declarations, file trees, README third-party table) and git metadata — no
hand-written listing values. Re-run from the repo root:

    python contracts/plugin-hub/v1/tools/generate_fixtures.py

Deterministic: same tree + same git tip => byte-identical outputs.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTRACT_DIR = HERE.parent                      # contracts/plugin-hub/v1
REPO = CONTRACT_DIR.parents[2]                  # repo root
OBS_BASE = "https://nebflow-releases.oss-cn-hangzhou.aliyuncs.com"
REPO_URL = "https://github.com/MashiroKai/stand"
ISSUES_URL = "https://github.com/MashiroKai/stand/issues"
PUBLISHER_OFFICIAL = {"id": "stand", "displayName": "Stand", "class": "official", "verified": True}

# Cross-platform byte-consistency recipe (README §6): committed blobs + the
# repository's own .gitattributes are the only line-ending authority. All git
# reads go through `git archive` with an explicit neutral config so the output
# never depends on the caller's core.autocrlf/core.eol or a working tree.
GIT_NEUTRAL_EOL = ["-c", "core.autocrlf=false", "-c", "core.eol=lf"]
# links.repo must not point at a commit that exists only locally — the catalog
# is published before the stand push, so use a clearly-marked placeholder.
PIN_PLACEHOLDER = "TBD-PIN-AFTER-STAND-PUSH"
PIN_NOTE = "待 stand 推送后重钉：TBD-PIN-AFTER-STAND-PUSH 为占位符，推送后替换为远端可达 commit SHA"

# Curated category seeds (draft quality; each is grounded in the package's real
# skills/engine-tools/viewers — T1 CI/审核 may refine before publishing).
CATEGORIES_BY_ID = {
    "browser-use": ["agent", "browser", "research"],
    "computer-use": ["agent", "desktop", "automation"],
    "design-cards": ["agent", "design"],
    "design-spec": ["agent", "design"],
    "document-production": ["agent", "document"],
    "engineering-methods": ["agent", "methodology"],
    "explorer-toolkit": ["agent", "methodology", "engineering"],
    "visual-report": ["agent", "visualization", "document"],
    "web-search-toolkit": ["agent", "search"],
    "website": ["agent", "website"],
    "office-viewers": ["canvas", "document"],
    "vcd-viewer": ["canvas", "visualization"],
}


def posix_rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def git_out(args: list[str]) -> str:
    return subprocess.check_output(
        ["git", "-C", str(REPO), *args], text=True, stderr=subprocess.PIPE
    ).strip()


def git_head_has_path(rel_path: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(REPO), "cat-file", "-e", f"HEAD:{rel_path}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def git_subdirs(rel_dir: str) -> list[str]:
    out = git_out(["ls-tree", "-d", "--name-only", f"HEAD:{rel_dir}"])
    return sorted(line for line in out.splitlines() if line)


@contextmanager
def export_git_subdir(rel_dir: str, ref: str = "HEAD"):
    """Export a committed subdirectory as a neutral temporary tree.

    `git archive` is invoked with `-c core.autocrlf=false -c core.eol=lf`, so
    the bytes depend only on committed blobs and the repo's `.gitattributes`
    (e.g. `*.cmd eol=crlf` stays CRLF on every platform). Untracked/ignored
    files in the working tree (e.g. `__pycache__`) can never leak in.
    """
    rel_dir = rel_dir.strip("/")
    cmd = [
        "git", "-C", str(REPO), *GIT_NEUTRAL_EOL,
        "archive", "--format=tar", ref, "--", rel_dir,
    ]
    try:
        tar_bytes = subprocess.check_output(cmd, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.decode("utf-8", "replace").strip() if exc.stderr else str(exc)
        raise SystemExit(f"git archive failed for {rel_dir!r}@{ref}: {msg}")
    prefix = rel_dir + "/"
    with tempfile.TemporaryDirectory(prefix="hub-export-") as td:
        root = Path(td)
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
            for m in tf.getmembers():
                if m.issym() or m.islnk():
                    raise SystemExit(f"refusing symlink in export: {m.name}")
                if m.isdir():
                    continue
                if not m.isfile():
                    continue
                if not m.name.startswith(prefix):
                    raise SystemExit(f"unexpected archive member outside {rel_dir!r}: {m.name}")
                rel = m.name[len(prefix):]
                parts = rel.split("/")
                if not rel or rel.startswith("/") or "\\" in rel or any(p in ("", ".", "..") for p in parts):
                    raise SystemExit(f"unsafe archive member path: {m.name!r}")
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tf.extractfile(m).read())
        yield root


def tree_files(root: Path) -> list[tuple[str, Path]]:
    out = []
    for dp, _dn, fn in os.walk(root):
        for name in fn:
            p = Path(dp) / name
            if p.is_file():
                out.append((posix_rel(p, root), p))
    out.sort(key=lambda t: t[0])
    return out


def digest_of_dir(root: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    files = tree_files(root)
    for rel, p in files:
        data = p.read_bytes()
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(data)
        h.update(b"\x00")
    return h.hexdigest(), len(files)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def zip_of_dir(root: Path) -> bytes:
    """Deterministic recipe from contracts/plugin-hub/v1/README.md §6."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, p in tree_files(root):
            zi = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            zi.external_attr = (0o100644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buf.getvalue()


def dir_last_commit_date(rel_dir: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(REPO), "log", "-1", "--format=%cI", "--", rel_dir], text=True
    ).strip()


def first_sentence(text: str) -> str:
    text = text.strip()
    for sep in ("。", ". "):
        idx = text.find(sep)
        if 0 <= idx <= 220:
            s = text[: idx + len(sep)].strip()
            return s if len(s) <= 240 else s[:238].rstrip() + "…"
    return text if len(text) <= 240 else text[:238].rstrip() + "…"


def normalize_viewers(raw_viewers: dict | None) -> list[dict]:
    """Mirror PluginViewerSpec.normalize output fields relevant to the contract."""
    if not raw_viewers:
        return []
    out = []
    for v in raw_viewers.get("viewers", []):
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or v.get("name") or "").strip()
        name = str(v.get("name") or v.get("id") or "").strip()
        if not vid or not name:
            continue
        label = v.get("label", name)
        exts = []
        for e in v.get("extensions") or []:
            e = str(e).strip().lower()
            if not e:
                continue
            if not e.startswith("."):
                e = "." + e
            exts.append(e)
        mimes = [str(m).strip().lower() for m in (v.get("mimeTypes") or []) if str(m).strip()]
        perms = v.get("permissions")
        if perms is None:
            perms = ["file.read"]
        else:
            perms = [str(x) for x in perms if str(x) in {"file.read", "export", "openExternal", "network", "largeFile"}]
        out.append(
            {
                "fullId": f"{v.get('_plugin', '')}/{vid}".lstrip("/"),
                "id": vid,
                "name": name,
                "label": label,
                "extensions": sorted(set(exts)),
                "mimeTypes": sorted(set(mimes)),
                "binary": bool(v.get("binary", False)),
                "priority": int(v.get("priority", 0) or 0),
                "entry": v.get("entry"),
                "permissions": perms,
                "minEngine": v.get("minEngine"),
            }
        )
    return out


def read_viewers_file(pkg: Path, manifest: dict) -> dict | None:
    ext = (manifest.get("extensions") or {}).get("org.nebflow/viewers")
    candidates = []
    if ext:
        candidates += [pkg / "org.nebflow" / ext, pkg / ext.lstrip("./")]
    candidates.append(pkg / "org.nebflow" / "viewers.json")
    for c in candidates:
        if c.is_file():
            return json.loads(c.read_text(encoding="utf-8"))
    contributes = (manifest.get("contributes") or {}).get("viewers")
    if isinstance(contributes, list):
        return {"schema": 1, "viewers": contributes}
    return None


def parse_office_third_party(pkg: Path) -> list[dict]:
    readme = (pkg / "README.md").read_text(encoding="utf-8")
    shas: dict[str, str] = {}
    for m in re.finditer(r"`([A-Za-z0-9_.-]+)` = npm .*?sha256 `([a-f0-9]{64})`", readme):
        shas[m.group(1)] = m.group(2)
    rows = []
    for line in readme.splitlines():
        if not line.startswith("|") or "viewers/vendor/" not in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 6:
            continue
        name_cell, vendor_file, version_cell, license_cell, url_cell, lic_file_cell = cells[:6]
        vendor_name = re.sub(r"`", "", vendor_file).split("/")[-1]
        url_match = re.search(r"https://\S+", url_cell)
        rows.append(
            {
                "name": re.sub(r"`", "", name_cell),
                "version": version_cell.strip("`"),
                "license": license_cell.split("（")[0].strip(),
                "url": url_match.group(0) if url_match else "",
                "sha256": shas.get(vendor_name),
                "licenseFile": re.sub(r"`", "", lic_file_cell),
            }
        )
    return rows


def build_listing(pkg: Path, rel_dir: str, pkg_id: str) -> dict:
    manifest = json.loads((pkg / "plugin.json").read_text(encoding="utf-8"))
    viewers_raw = read_viewers_file(pkg, manifest)
    viewers = normalize_viewers({**(viewers_raw or {}), "viewers": [{**v, "_plugin": pkg_id} for v in (viewers_raw or {}).get("viewers", [])]})
    # kind: declared wins, otherwise infer from content (SPEC §2.1)
    declared = manifest.get("kind")
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, list) and declared:
        kind = [k for k in declared if k in ("agent", "canvas")]
    else:
        inferred = []
        if (pkg / "skills").is_dir() or (pkg / "mcp.json").is_file() or (pkg / "Plugin.md").is_file():
            inferred.append("agent")
        if any(v.get("entry") for v in viewers):
            inferred.append("canvas")
        kind = inferred
    skill_ids = sorted(
        d.name for d in (pkg / "skills").iterdir() if d.is_dir() and (d / "SKILL.md").is_file()
    ) if (pkg / "skills").is_dir() else []
    exts = sorted({e for v in viewers for e in v["extensions"]})
    perms = sorted({p for v in viewers for p in v["permissions"]})
    tags = sorted(set(skill_ids + [e.lstrip(".") for e in exts]))
    categories = CATEGORIES_BY_ID.get(pkg_id, sorted(set(kind)))
    min_engines = []
    engines = manifest.get("engines") or {}
    if isinstance(engines.get("stand"), str):
        min_engines.append(engines["stand"].lstrip(">=").strip())
    for v in viewers:
        if v.get("minEngine"):
            min_engines.append(str(v["minEngine"]))
    min_engine = max(min_engines, key=lambda s: tuple(int(x) for x in re.findall(r"\d+", s)[:3] or [0])) if min_engines else None
    size = sum(p.stat().st_size for _, p in tree_files(pkg))
    third_party = parse_office_third_party(pkg) if pkg_id == "office-viewers" else []
    desc = manifest.get("description", "")
    return {
        "schema": 1,
        "id": pkg_id,
        "title": pkg_id,
        "summary": first_sentence(desc),
        "description": desc,
        "icon": None,
        "kind": kind,
        "categories": categories,
        "tags": tags,
        "screenshots": [],
        "changelog": None,
        "links": {
            "repo": f"{REPO_URL}/tree/{PIN_PLACEHOLDER}/{rel_dir}",
            "homepage": None,
            "issues": ISSUES_URL,
            "note": PIN_NOTE,
        },
        "license": manifest.get("license"),
        "permissionsSummary": perms,
        "extensions": exts,
        "thirdParty": third_party,
        "minEngine": min_engine,
        "sizeBytes": size,
        "publisher": PUBLISHER_OFFICIAL,
        "updatedAt": dir_last_commit_date(rel_dir),
        "status": "published",
    }, manifest, viewers, min_engine


def build_manifest_entry(pkg: Path, pkg_id: str, listing: dict, manifest: dict, zip_bytes: bytes, digest: str) -> dict:
    schema_str = "1.1.0" if "1.1.0" in manifest.get("$schema", "") else "1.0.0"
    return {
        "schema": 1,
        "id": pkg_id,
        "sequence": 1,
        "versions": [
            {
                "version": manifest["version"],
                "publishedAt": listing["updatedAt"],
                "notesUrl": None,
                "channel": "stable",
                "yanked": False,
                "requires": {"manifestSchema": schema_str, "minEngine": listing["minEngine"]},
                "artifacts": [
                    {
                        "format": "zip",
                        "sizeBytes": len(zip_bytes),
                        "sha256": sha256_bytes(zip_bytes),
                        "digest": digest,
                        "url": f"{OBS_BASE}/plugins/{pkg_id}/{manifest['version']}/{pkg_id}-{manifest['version']}.zip",
                    }
                ],
            }
        ],
    }


def write_text_lf(path: Path, text: str) -> None:
    """Write UTF-8 with LF line endings on every platform (never os.linesep)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def write_json(path: Path, obj: dict) -> None:
    write_text_lf(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def normalize_manifest_snapshot(pkg_id: str, manifest: dict) -> dict:
    return {
        "id": manifest.get("name"),
        "version": manifest.get("version"),
        "schema": manifest.get("$schema"),
        "kind": manifest.get("kind"),
        "engines": manifest.get("engines"),
        "license": manifest.get("license"),
        "author": manifest.get("author"),
    }


def main() -> None:
    # ── 1. Minimal synthetic fixture package (schema 1.1.0 + inline contributes.viewers) ──
    minimal_dir = CONTRACT_DIR / "fixtures" / "minimal" / "package"
    (minimal_dir / "viewers").mkdir(parents=True, exist_ok=True)
    write_json(
        minimal_dir / "plugin.json",
        {
            "$schema": "https://mystand.space/schemas/plugin/1.1.0/plugin.schema.json",
            "name": "minimal-viewer",
            "version": "1.0.0",
            "kind": ["canvas"],
            "engines": {"stand": ">=2026.12.0"},
            "description": "Minimal golden fixture package with an inline contributes.viewers declaration.",
            "author": {"name": "Stand"},
            "license": "MIT",
            "contributes": {
                "viewers": [
                    {
                        "id": "demo",
                        "name": "demo",
                        "label": {"en": "Demo Viewer", "zh": "演示查看器"},
                        "extensions": [".demo"],
                        "mimeTypes": ["text/x-demo"],
                        "binary": False,
                        "priority": 50,
                        "entry": "viewers/demo.html",
                        "permissions": ["file.read"],
                        "minEngine": "2026.12.0",
                    }
                ]
            },
        },
    )
    write_text_lf(
        minimal_dir / "viewers" / "demo.html",
        "<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>Demo Viewer</title></head>\n"
        "<body><pre id=\"out\">minimal-viewer fixture</pre></body></html>\n",
    )
    write_text_lf(
        minimal_dir / "README.md",
        "# minimal-viewer\n\nGolden fixture for the Plugin Hub v1 contract (schema 1.1.0, inline `contributes.viewers`).\n",
    )
    write_text_lf(minimal_dir / "LICENSE", "MIT License\n\nCopyright (c) 2026 Stand\n")

    minimal_zip = zip_of_dir(minimal_dir)
    minimal_digest, minimal_files = digest_of_dir(minimal_dir)
    minimal_zip_path = CONTRACT_DIR / "fixtures" / "minimal" / "minimal-viewer-1.0.0.zip"
    minimal_zip_path.write_bytes(minimal_zip)
    minimal_manifest = json.loads((minimal_dir / "plugin.json").read_text(encoding="utf-8"))
    minimal_viewers_raw = read_viewers_file(minimal_dir, minimal_manifest) or {}
    minimal_viewers = normalize_viewers(
        {**minimal_viewers_raw, "viewers": [{**v, "_plugin": "minimal-viewer"} for v in minimal_viewers_raw.get("viewers", [])]}
    )
    minimal_expected = {
        "contract": "plugin-hub/v1",
        "id": "minimal-viewer",
        "version": "1.0.0",
        "source": "synthetic",
        "digest": minimal_digest,
        "sha256": sha256_bytes(minimal_zip),
        "fileCount": minimal_files,
        "sizeBytes": sum(p.stat().st_size for _, p in tree_files(minimal_dir)),
        "zipSizeBytes": len(minimal_zip),
        "files": [rel for rel, _ in tree_files(minimal_dir)],
        "manifestNormalized": normalize_manifest_snapshot("minimal-viewer", minimal_manifest),
        "viewerSource": "contributes.viewers",
        "viewers": minimal_viewers,
    }
    write_json(CONTRACT_DIR / "fixtures" / "minimal" / "expected.json", minimal_expected)
    minimal_listing = {
        "schema": 1,
        "id": "minimal-viewer",
        "title": "minimal-viewer",
        "summary": first_sentence(minimal_manifest["description"]),
        "description": minimal_manifest["description"],
        "icon": None,
        "kind": ["canvas"],
        "categories": ["canvas"],
        "tags": ["demo"],
        "screenshots": [],
        "changelog": None,
        "links": {
            "repo": f"{REPO_URL}/tree/{PIN_PLACEHOLDER}/contracts/plugin-hub/v1/fixtures/minimal/package",
            "homepage": None,
            "issues": ISSUES_URL,
            "note": PIN_NOTE,
        },
        "license": "MIT",
        "permissionsSummary": ["file.read"],
        "extensions": [".demo"],
        "thirdParty": [],
        "minEngine": "2026.12.0",
        "sizeBytes": minimal_expected["sizeBytes"],
        "publisher": PUBLISHER_OFFICIAL,
        "updatedAt": "2026-12-19T18:00:00+08:00",
        "status": "published",
    }
    write_json(CONTRACT_DIR / "fixtures" / "minimal" / "listing.json", minimal_listing)
    minimal_manifest_wire = build_manifest_entry(minimal_dir, "minimal-viewer", minimal_listing, minimal_manifest, minimal_zip, minimal_digest)
    write_json(CONTRACT_DIR / "fixtures" / "minimal" / "manifest.json", minimal_manifest_wire)

    # ── 2. office-viewers real fixture (read from the committed tree) ──
    with export_git_subdir("examples/office-viewers") as office_pkg:
        office_listing, office_manifest, office_viewers, office_min = build_listing(
            office_pkg, "examples/office-viewers", "office-viewers"
        )
        office_digest, office_files = digest_of_dir(office_pkg)
        office_zip = zip_of_dir(office_pkg)
        office_size = sum(p.stat().st_size for _, p in tree_files(office_pkg))
        office_file_list = [rel for rel, _ in tree_files(office_pkg)]
        office_expected = {
            "contract": "plugin-hub/v1",
            "id": "office-viewers",
            "version": office_manifest["version"],
            "source": "examples/office-viewers",
            "digest": office_digest,
            "sha256": sha256_bytes(office_zip),
            "fileCount": office_files,
            "sizeBytes": office_size,
            "zipSizeBytes": len(office_zip),
            "files": office_file_list,
            "manifestNormalized": normalize_manifest_snapshot("office-viewers", office_manifest),
            "viewerSource": "org.nebflow/viewers.json",
            "viewers": office_viewers,
        }
        office_manifest_wire = build_manifest_entry(
            office_pkg, "office-viewers", office_listing, office_manifest, office_zip, office_digest
        )
    (CONTRACT_DIR / "fixtures" / "office-viewers").mkdir(parents=True, exist_ok=True)
    (CONTRACT_DIR / "fixtures" / "office-viewers" / "office-viewers-0.1.0.zip").write_bytes(office_zip)
    write_json(CONTRACT_DIR / "fixtures" / "office-viewers" / "expected.json", office_expected)
    write_json(CONTRACT_DIR / "fixtures" / "office-viewers" / "listing.json", office_listing)
    write_json(CONTRACT_DIR / "fixtures" / "office-viewers" / "manifest.json", office_manifest_wire)

    # ── 3. 12 official listing drafts (committed packages only) ────────
    package_specs: list[tuple[str, str]] = []
    for name in git_subdirs("src/main/resources/seed/plugins"):
        rel = f"src/main/resources/seed/plugins/{name}"
        if git_head_has_path(f"{rel}/plugin.json"):
            package_specs.append((name, rel))
    for name in git_subdirs("examples"):
        rel = f"examples/{name}"
        if git_head_has_path(f"{rel}/plugin.json"):
            package_specs.append((name, rel))

    index_entries = []
    updated_dates = []
    listing_dir = CONTRACT_DIR / "listings"
    listing_dir.mkdir(parents=True, exist_ok=True)
    for pkg_id, rel_dir in package_specs:
        with export_git_subdir(rel_dir) as pkg:
            listing, manifest, _viewers, min_engine = build_listing(pkg, rel_dir, pkg_id)
        updated_dates.append(listing["updatedAt"])
        write_json(listing_dir / f"{pkg_id}.json", listing)
        index_entries.append(
            {
                "id": pkg_id,
                "latest": manifest["version"],
                "sequence": 1,
                "kind": listing["kind"],
                "categories": listing["categories"],
                "tags": listing["tags"],
                "icon": None,
                "summary": listing["summary"],
                "publisher": listing["publisher"],
            }
        )
    index_entries.sort(key=lambda e: e["id"])
    fixture_index = {
        "schema": 1,
        "sequence": 1,
        "updatedAt": max(updated_dates),
        "minCompatibleEngine": "2026.12.0",
        "plugins": index_entries,
    }
    write_json(CONTRACT_DIR / "fixtures" / "index.json", fixture_index)
    print(f"generated {len(package_specs)} listings; minimal digest={minimal_digest}; office digest={office_digest}")
    print(f"minimal sha256={sha256_bytes(minimal_zip)}; office sha256={sha256_bytes(office_zip)}")


if __name__ == "__main__":
    main()
