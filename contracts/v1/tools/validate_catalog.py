#!/usr/bin/env python3
"""Validate a Plugin Hub v1 static catalog directory (T0 #5278 contract).

Checks a catalog layout (the shape the directory-repo CI publishes and the
official site serves) against the three frozen JSON Schemas and re-derives the
security-relevant values from the bytes on disk:

    python contracts/plugin-hub/v1/tools/validate_catalog.py <catalog_root>
    python contracts/plugin-hub/v1/tools/validate_catalog.py   # defaults to ../fixtures

Per index entry:
  - index.json / <id>/manifest.json / <id>/listing.json schema-validate
    (JSON Schema 2020-12, requires the `jsonschema` package);
  - id matches the PluginRegistry.validPluginName rule (§5.5);
  - manifest.id == entry.id and entry.latest is listed in manifest.versions;
  - publisher.class in official|verified|community;
  - listing (optional) coherent with the index entry (kind/categories/tags/
    summary/publisher copied fields must match — the CI writes them together);
  - every zip artifact that resolves to a local file: sizeBytes + sha256
    recomputed from the bytes, extraction fence checked (no absolute paths,
    backslashes, `..` segments, package root must be flat with plugin.json),
    and the content-tree digest recomputed with the exact PluginRegistry.
    computeDigest recipe (sorted posix rel paths, each `rel\\0 data \\0`) must
    equal the declared digest;
  - golden `expected.json` sidecars (fixtures/) cross-checked.

Artifacts that cannot be resolved locally (remote-only URLs) produce a WARN
line and are skipped — byte checks need the artifact on disk.

Exit 0 = no FAIL lines; exit 1 = at least one FAIL. WARN never fails.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import posixpath
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

try:
    import jsonschema
except ImportError:  # pragma: no cover
    print("FAIL tool: the `jsonschema` package is required (pip install jsonschema)")
    sys.exit(1)

HERE = Path(__file__).resolve().parent
CONTRACT_DIR = HERE.parent

MAX_ZIP_ENTRIES = 4096
MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
PUBLISHER_CLASSES = {"official", "verified", "community"}
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def valid_plugin_name(n: str) -> bool:
    """Mirror of PluginRegistry.validPluginName (§5.5: 1-64 of a-z 0-9 - .)."""
    return bool(
        n
        and len(n) <= 64
        and all(c.isdigit() or ("a" <= c <= "z") or c in "-." for c in n)
        and (n[0].isdigit() or "a" <= n[0] <= "z")
        and (n[-1].isdigit() or "a" <= n[-1] <= "z")
        and "--" not in n
        and ".." not in n
    )


class Report:
    def __init__(self) -> None:
        self.ok = 0
        self.warn = 0
        self.fail = 0

    def line(self, kind: str, path: str, msg: str) -> None:
        print(f"{kind} {path}: {msg}")
        if kind == "OK":
            self.ok += 1
        elif kind == "WARN":
            self.warn += 1
        else:
            self.fail += 1

    def okf(self, path: str, msg: str) -> None:
        self.line("OK", path, msg)

    def warnf(self, path: str, msg: str) -> None:
        self.line("WARN", path, msg)

    def failf(self, path: str, msg: str) -> None:
        self.line("FAIL", path, msg)


def load_json(path: Path) -> tuple[object | None, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:  # noqa: BLE001 - report anything unreadable
        return None, str(exc)


def schema_check(rep: Report, path: Path, schema_path: str, data: object) -> bool:
    schema, err = load_json(CONTRACT_DIR / schema_path)
    if err or schema is None:
        rep.failf(str(path), f"contract schema unreadable ({schema_path}): {err}")
        return False
    try:
        jsonschema.validators.validator_for(schema)(schema).validate(data)
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "(root)"
        rep.failf(str(path), f"schema violation at {where}: {exc.message}")
        return False
    rep.okf(str(path), f"schema {Path(schema_path).name} valid")
    return True


def tree_digest(entries: list[tuple[str, bytes]]) -> tuple[str, int]:
    """Exact mirror of PluginRegistry.computeDigest / generate_fixtures.digest_of_dir."""
    h = hashlib.sha256()
    for rel, data in sorted(entries):
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(data)
        h.update(b"\x00")
    return h.hexdigest(), len(entries)


def zip_entries(rep: Report, path: Path, data: bytes) -> list[tuple[str, bytes]] | None:
    """Fenced in-memory extraction: returns (posix rel, bytes) pairs or None on fence/layout failure."""
    bad: list[str] = []
    entries: list[tuple[str, bytes]] = []
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                rep.failf(str(path), f"zip holds {len(infos)} entries (> {MAX_ZIP_ENTRIES})")
                return None
            for info in infos:
                name = info.filename
                if name.endswith("/"):
                    continue
                if name.startswith("/") or "\\" in name or "\x00" in name:
                    bad.append(name)
                    continue
                parts = name.split("/")
                if any(p in ("", ".", "..") or ":" in p for p in parts):
                    bad.append(name)
                    continue
                content = z.read(info)
                total += len(content)
                if total > MAX_UNCOMPRESSED_BYTES:
                    rep.failf(str(path), f"zip inflates beyond {MAX_UNCOMPRESSED_BYTES} bytes")
                    return None
                entries.append((name, content))
    except zipfile.BadZipFile as exc:
        rep.failf(str(path), f"unreadable zip: {exc}")
        return None
    if bad:
        rep.failf(str(path), f"fence violation in entries: {bad[:5]}")
        return None
    if "plugin.json" not in [n for n, _ in entries]:
        rep.failf(str(path), "zip root has no plugin.json (package root must be flat, §2.3)")
        return None
    return entries


def resolve_local_artifact(catalog: Path, url: str, manifest_dir: Path, pid: str, version: str) -> Path | None:
    """Map an artifact URL to a local file: URL path under the catalog root,
    then the conventional layout next to the manifest, then a fixtures sibling."""
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.path:
        rel = unquote(parsed.path).lstrip("/")
        cand = catalog / rel
        if cand.is_file():
            return cand
        cand = catalog / "plugins" / rel
        if cand.is_file():
            return cand
    for cand in (
        manifest_dir / f"{pid}-{version}.zip",
        catalog / pid / f"{pid}-{version}.zip",
    ):
        if cand.is_file():
            return cand
    return None


def check_artifact(
    rep: Report,
    zip_path: Path,
    pid: str,
    version: str,
    declared: dict,
    expected: dict | None,
) -> None:
    data = zip_path.read_bytes()
    label = f"{pid}@{version}"
    if declared.get("sizeBytes") is not None and declared["sizeBytes"] != len(data):
        rep.failf(str(zip_path), f"{label}: sizeBytes {declared['sizeBytes']} != on-disk {len(data)}")
        return
    rep.okf(str(zip_path), f"{label}: sizeBytes {len(data)} matches" if declared.get("sizeBytes") is not None else f"{label}: size {len(data)} (undeclared, skipped)")
    sha = hashlib.sha256(data).hexdigest()
    want_sha = (declared.get("sha256") or "").lower()
    if not HEX64.match(want_sha):
        rep.failf(str(zip_path), f"{label}: sha256 missing/invalid on the manifest artifact")
        return
    if sha != want_sha:
        rep.failf(str(zip_path), f"{label}: sha256 mismatch — manifest {want_sha[:12]}…, bytes {sha[:12]}…")
        return
    rep.okf(str(zip_path), f"{label}: sha256 {sha[:12]}… recomputed match")
    entries = zip_entries(rep, zip_path, data)
    if entries is None:
        return
    digest, files = tree_digest(entries)
    want_digest = (declared.get("digest") or "").lower()
    if not HEX64.match(want_digest):
        rep.failf(str(zip_path), f"{label}: digest missing/invalid on the manifest artifact")
        return
    if digest != want_digest:
        rep.failf(str(zip_path), f"{label}: content digest mismatch — manifest {want_digest[:12]}…, extracted tree {digest[:12]}…")
        return
    rep.okf(str(zip_path), f"{label}: tree digest {digest[:12]}… recomputed over {files} files")
    if expected is not None:
        for key, got in (("sha256", sha), ("digest", digest)):
            want = str(expected.get(key, "")).lower()
            if want and want != got:
                rep.failf(str(zip_path), f"{label}: golden expected.json {key} disagrees ({want[:12]}… vs {got[:12]}…)")
                return
        want_files = expected.get("files")
        if isinstance(want_files, list) and sorted(want_files) != sorted(n for n, _ in entries):
            rep.failf(str(zip_path), f"{label}: golden file list disagrees")
            return
        rep.okf(str(zip_path), f"{label}: golden expected.json cross-check passed")


def validate_entry(
    rep: Report,
    catalog: Path,
    index_dir: Path,
    entry: dict,
    index_coherence: bool = True,
) -> None:
    pid = entry.get("id", "")
    if not valid_plugin_name(pid):
        rep.failf(f"index[{pid}]", f"id violates §5.5 name rule: {pid!r}")
        return
    pub = entry.get("publisher") or {}
    if pub.get("class") not in PUBLISHER_CLASSES:
        rep.failf(f"index[{pid}]", f"publisher.class {pub.get('class')!r} not in {sorted(PUBLISHER_CLASSES)}")
        return
    if not pub.get("id") or not pub.get("displayName"):
        rep.failf(f"index[{pid}]", "publisher.id / publisher.displayName required")
        return
    rep.okf(f"index[{pid}]", "id + publisher coherent")

    # manifest resolution (contract §3: manifest field or <indexDir>/<id>/manifest.json)
    manifest_ref = entry.get("manifest")
    manifest_path: Path | None = None
    if isinstance(manifest_ref, str) and manifest_ref.strip():
        parsed = urlparse(manifest_ref)
        if parsed.scheme in ("http", "https"):
            rel = unquote(parsed.path).lstrip("/")
            cand = catalog / rel
            if cand.is_file():
                manifest_path = cand
            else:
                rep.warnf(f"index[{pid}]", f"manifest URL not locally resolvable ({manifest_ref}) — skipped")
        else:
            cand = index_dir / manifest_ref
            manifest_path = cand if cand.is_file() else None
            if manifest_path is None:
                rep.warnf(f"index[{pid}]", f"manifest ref {manifest_ref!r} not found — skipped")
    else:
        cand = index_dir / pid / "manifest.json"
        if cand.is_file():
            manifest_path = cand
        else:
            rep.warnf(f"index[{pid}]", "no manifest.json found for entry — skipped")

    versions: list[dict] = []
    manifest_dir = index_dir
    if manifest_path is not None:
        manifest, err = load_json(manifest_path)
        if err or not isinstance(manifest, dict):
            rep.failf(str(manifest_path), f"unreadable/invalid JSON: {err}")
        elif schema_check(rep, manifest_path, "manifest.schema.json", manifest):
            if manifest.get("id") != pid:
                rep.failf(str(manifest_path), f"manifest.id {manifest.get('id')!r} != index entry {pid!r}")
            else:
                rep.okf(str(manifest_path), f"manifest.id == {pid}")
            versions = [v for v in manifest.get("versions", []) if isinstance(v, dict)]
            manifest_dir = manifest_path.parent
            latest = entry.get("latest")
            if latest and not any(v.get("version") == latest for v in versions):
                rep.failf(str(manifest_path), f"index latest {latest!r} not listed in manifest versions")

    # listing resolution + coherence (contract §4)
    listing_path = manifest_dir / "listing.json"
    if listing_path.is_file():
        listing, err = load_json(listing_path)
        if err or not isinstance(listing, dict):
            rep.failf(str(listing_path), f"unreadable/invalid JSON: {err}")
        elif schema_check(rep, listing_path, "listing.schema.json", listing):
            if listing.get("id") != pid:
                rep.failf(str(listing_path), f"listing.id {listing.get('id')!r} != {pid!r}")
            elif not index_coherence:
                rep.okf(str(listing_path), f"listing.id == {pid} (standalone: index coherence n/a)")
            else:
                diffs = [
                    field
                    for field in ("kind", "categories", "tags", "summary", "publisher")
                    if entry.get(field) != listing.get(field)
                ]
                if diffs:
                    rep.failf(str(listing_path), f"index↔listing incoherent fields: {diffs}")
                else:
                    rep.okf(str(listing_path), "listing coherent with index entry")
    elif pid in ("office-viewers", "minimal-viewer"):
        rep.warnf(f"index[{pid}]", "golden fixture without listing.json beside manifest")

    # zip artifacts (latest version first-class; others when locally resolvable)
    expected_path = manifest_dir / "expected.json"
    expected = None
    if expected_path.is_file():
        expected, _ = load_json(expected_path)
        if not isinstance(expected, dict):
            expected = None
    checked = 0
    for ventry in versions:
        version = str(ventry.get("version", ""))
        for artifact in ventry.get("artifacts", []) or []:
            if artifact.get("format") not in (None, "zip"):
                continue
            url = artifact.get("url") or ""
            local = resolve_local_artifact(catalog, url, manifest_dir, pid, str(version))
            if local is None:
                rep.warnf(f"{pid}@{version}", f"artifact not locally resolvable ({url}) — byte checks skipped")
                continue
            check_artifact(rep, local, pid, str(version), artifact, expected if ventry.get("version") == entry.get("latest") else None)
            checked += 1
    if manifest_path is not None and checked == 0 and versions:
        rep.warnf(f"index[{pid}]", "no artifact byte-checked (all remote-only)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a Plugin Hub v1 static catalog directory")
    ap.add_argument("catalog", nargs="?", default=str(CONTRACT_DIR / "fixtures"), help="catalog root (default: contract fixtures)")
    args = ap.parse_args()
    catalog = Path(args.catalog).resolve()
    rep = Report()
    if not catalog.is_dir():
        rep.failf(str(catalog), "catalog root is not a directory")
        return 1

    index_path = catalog / "index.json"
    index, err = load_json(index_path)
    if err or not isinstance(index, dict):
        rep.failf(str(index_path), f"unreadable/invalid JSON: {err}")
        return 1
    if not schema_check(rep, index_path, "index.schema.json", index):
        return 1
    plugins = index.get("plugins") or []
    if not isinstance(plugins, list) or not plugins:
        rep.failf(str(index_path), "plugins[] empty or missing")
        return 1
    ids = [e.get("id") for e in plugins if isinstance(e, dict)]
    if len(ids) != len(set(ids)):
        rep.failf(str(index_path), f"duplicate ids in plugins[]: {[i for i in ids if ids.count(i) > 1]}")
    rep.okf(str(index_path), f"{len(plugins)} entries (minCompatibleEngine={index.get('minCompatibleEngine')})")
    for entry in plugins:
        if isinstance(entry, dict):
            validate_entry(rep, catalog, catalog, entry)

    # standalone manifests (golden fixture dirs not referenced by the index,
    # e.g. fixtures/minimal — the directory name is a layout detail, the id
    # comes from the manifest itself) — schema + artifact checks, no index coherence
    visited = set(ids)
    for manifest_path in sorted(catalog.glob("*/manifest.json")):
        if manifest_path.parent.name in visited:
            continue
        manifest, err = load_json(manifest_path)
        if err or not isinstance(manifest, dict):
            rep.failf(str(manifest_path), f"unreadable/invalid JSON: {err}")
            continue
        if not schema_check(rep, manifest_path, "manifest.schema.json", manifest):
            continue
        pid = str(manifest.get("id") or manifest_path.parent.name)
        versions = [v.get("version") for v in manifest.get("versions", []) if isinstance(v, dict)]
        rel_ref = manifest_path.relative_to(catalog).as_posix()
        synthetic_entry = {
            "id": pid,
            "latest": versions[0] if versions else None,
            "manifest": rel_ref,
            "publisher": {"id": "stand", "displayName": "Stand", "class": "official"},
        }
        validate_entry(rep, catalog, catalog, synthetic_entry, index_coherence=False)

    print(f"\nsummary: {rep.ok} ok, {rep.warn} warn, {rep.fail} fail — catalog {catalog}")
    return 0 if rep.fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
