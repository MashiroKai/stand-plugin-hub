#!/usr/bin/env python3
"""stand-plugin-hub CI tool (T1 #5280).

Contract: contracts/v1/README.md (T0 #5278, frozen). Read-side truth:
stand PluginRegistry.computeDigest / PluginSourceCheck / PluginSourceInstall.

Subcommands:
  validate         structural checks of publishers/plugins data + T0 drift gate
  build            export pinned sources -> validate packages -> deterministic zip
                   -> sha256 + content-tree digest -> golden self-check
                   -> dist/plugins/** + dist/zips/** + dist/build-table.json
  upload           PUT dist zips + static JSON faces (index[-beta], manifest[-beta]
                   mirrors, both channels) to the OSS releases bucket (Aliyun OSS V1 sig, stdlib)
  publish-website  mirror dist/plugins/** into the website repo public/plugins/**
                   (path whitelist + ff-only check + fixed commit format; no force, no rebase)

Cross-platform byte rule (contract README §6.1): package bytes come ONLY from
`git archive` of a pinned 40-hex ref, invoked with `-c core.autocrlf=false
-c core.eol=lf`, so output depends solely on committed blobs and the source
repo's .gitattributes — never on the caller's working tree or EOL config.
"""
from __future__ import annotations

import argparse
import base64
import email.utils
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts" / "v1"
T0_LISTINGS_DIR = CONTRACTS_DIR / "listings"
FIXTURES_DIR = CONTRACTS_DIR / "fixtures"

SHA40 = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[a-z0-9.-]{1,64}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]*$")
GIT_NEUTRAL_EOL = ["-c", "core.autocrlf=false", "-c", "core.eol=lf"]

OBS_BASE_DEFAULT = "https://nebflow-releases.oss-cn-hangzhou.aliyuncs.com"
OSS_HOST_DEFAULT = ("nebflow-releases", "oss-cn-hangzhou.aliyuncs.com")
MANIFEST_SCHEMAS = {"1.0.0", "1.1.0"}
VIEWER_PERMS = {"file.read", "export", "openExternal", "network", "largeFile"}
VIEWER_ENTRY_MAX_BYTES = 2 * 1024 * 1024
VIEWERS_DIR_MAX_BYTES = 20 * 1024 * 1024
ZIP_MAX_BYTES = 256 * 1024 * 1024
GOLDEN_ID, GOLDEN_VERSION = "office-viewers", "0.1.0"
COMMITTER = ("nebflow-hub-bot", "bot@mystand.space")


def fail(msg: str) -> None:
    print(f"[hub] ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_lf(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def version_key(v: str):
    key = []
    for part in re.findall(r"[0-9A-Za-z]+", v):
        key.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    return key


# ── source export (contract §6.1: pinned refs via git archive, neutral EOL) ──

def export_subdir(repo_dir: Path, rel_dir: str, ref: str) -> Path:
    cmd = ["git", "-C", str(repo_dir), *GIT_NEUTRAL_EOL,
           "archive", "--format=tar", ref, "--", rel_dir]
    try:
        tar_bytes = subprocess.check_output(cmd, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.decode("utf-8", "replace").strip() if exc.stderr else str(exc)
        fail(f"git archive failed for {rel_dir!r}@{ref[:12]} in {repo_dir}: {msg}")
    prefix = rel_dir.strip("/") + "/"
    root = Path(tempfile.mkdtemp(prefix="hub-src-"))
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for m in tf.getmembers():
            if m.issym() or m.islnk():
                fail(f"refusing symlink in export: {m.name}")
            if m.isdir() or not m.isfile():
                continue
            if not m.name.startswith(prefix):
                fail(f"unexpected archive member outside {rel_dir!r}: {m.name}")
            rel = m.name[len(prefix):]
            parts = rel.split("/")
            if not rel or rel.startswith("/") or "\\" in rel or any(p in ("", ".", "..") for p in parts):
                fail(f"unsafe archive member path: {m.name!r}")
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tf.extractfile(m).read())
    return root


def source_repo(args, repo: str, ref: str) -> Path:
    """Local checkout for a pinned (repo, ref): --local-source-root git repo or a fresh shallow fetch."""
    if args.local_source_root:
        probe = subprocess.run(["git", "-C", str(args.local_source_root), "cat-file", "-e", f"{ref}^{{commit}}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode != 0:
            fail(f"--local-source-root {args.local_source_root} lacks {ref[:12]}; run: git fetch origin {ref}")
        return Path(args.local_source_root)
    td = Path(tempfile.mkdtemp(prefix="hub-fetch-"))
    subprocess.run(["git", "-C", str(td), "init", "-q"], check=True)
    url = f"https://github.com/{repo}.git"
    fetched = subprocess.run(["git", "-C", str(td), "fetch", "--depth", "1", url, ref],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if fetched.returncode != 0:
        fail(f"fetch {repo}@{ref[:12]} failed: {fetched.stderr.decode('utf-8', 'replace').strip()}")
    return td


# ── digest / zip (byte-aligned with PluginRegistry.computeDigest & T0 fixtures) ──

def tree_files(root: Path):
    out = []
    for dp, _dn, fn in os.walk(root):
        for name in fn:
            p = Path(dp) / name
            if p.is_file():
                out.append((p.relative_to(root).as_posix(), p))
    out.sort(key=lambda t: t[0])
    return out


def digest_of_dir(root: Path):
    h = hashlib.sha256()
    files = tree_files(root)
    for rel, p in files:
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(p.read_bytes())
        h.update(b"\x00")
    return h.hexdigest(), len(files)


def zip_of_dir(root: Path) -> bytes:
    """Deterministic recipe from contracts/v1/README.md §6."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, p in tree_files(root):
            zi = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            zi.external_attr = (0o100644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buf.getvalue()


# ── package validation (mirrors PluginViewerSpec / PluginSourceCheck fences) ──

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


def safe_entry_path(pkg: Path, entry) -> Path | None:
    if not isinstance(entry, str) or not entry.strip():
        return None
    rel = entry.strip().lstrip("/")
    parts = rel.split("/")
    if not rel or "\\" in rel or "\x00" in rel or any(p in ("", ".", "..") for p in parts):
        return None
    p = pkg / rel
    return p if p.is_file() else None


def validate_package(pkg_id: str, pkg: Path, manifest: dict, listing: dict) -> None:
    name = manifest.get("name")
    if name != pkg_id:
        fail(f"{pkg_id}: plugin.json name {name!r} != catalog id")
    schema_url = manifest.get("$schema") or ""
    if not any(s in schema_url for s in MANIFEST_SCHEMAS):
        fail(f"{pkg_id}: plugin.json $schema not in {sorted(MANIFEST_SCHEMAS)}: {schema_url!r}")
    if not manifest.get("version") or not VERSION_RE.match(str(manifest["version"])):
        fail(f"{pkg_id}: plugin.json version invalid: {manifest.get('version')!r}")
    license_id = manifest.get("license")
    if not license_id:
        fail(f"{pkg_id}: plugin.json license missing (T1 ruling: official packages carry MIT)")
    if listing.get("license") != license_id:
        fail(f"{pkg_id}: listing.license {listing.get('license')!r} != plugin.json license {license_id!r}")
    if not (pkg / "LICENSE").is_file():
        fail(f"{pkg_id}: LICENSE file missing")
    if not (pkg / "README.md").is_file():
        fail(f"{pkg_id}: README.md missing")

    kind = listing.get("kind") or []
    if not kind or not set(kind) <= {"agent", "canvas"}:
        fail(f"{pkg_id}: listing.kind invalid: {kind!r}")
    viewers_raw = read_viewers_file(pkg, manifest)
    viewers = (viewers_raw or {}).get("viewers", [])
    has_entry = False
    for v in viewers:
        if not isinstance(v, dict):
            fail(f"{pkg_id}: viewer contribution not an object")
        perms = v.get("permissions")
        if perms is None:
            perms = ["file.read"]
        bad = [p for p in perms if p not in VIEWER_PERMS]
        if bad:
            fail(f"{pkg_id}: viewer {v.get('id')!r} permissions outside enum: {bad}")
        if v.get("entry"):
            ep = safe_entry_path(pkg, v["entry"])
            if ep is None:
                fail(f"{pkg_id}: viewer {v.get('id')!r} entry not found in package: {v['entry']!r}")
            if ep.stat().st_size > VIEWER_ENTRY_MAX_BYTES:
                fail(f"{pkg_id}: viewer entry {v['entry']!r} exceeds 2MB")
            has_entry = True
    if "canvas" in kind and not has_entry:
        fail(f"{pkg_id}: kind contains canvas but no viewer declares an entry")
    if "agent" in kind and not ((pkg / "skills").is_dir() or (pkg / "mcp.json").is_file()):
        fail(f"{pkg_id}: kind contains agent but no skills/ or mcp.json")
    viewers_dir = pkg / "viewers"
    if viewers_dir.is_dir():
        vbytes = sum(p.stat().st_size for _, p in tree_files(viewers_dir))
        if vbytes > VIEWERS_DIR_MAX_BYTES:
            fail(f"{pkg_id}: viewers/ tree exceeds 20MB ({vbytes} bytes)")


# ── validate ──

def drift_excluded(node, t0, path: str, diffs: list[str]) -> bool:
    """Collect diffs vs the T0 draft excluding the sanctioned fields."""
    if isinstance(node, dict) and isinstance(t0, dict):
        for k in sorted(set(node) | set(t0)):
            p = f"{path}.{k}" if path else k
            if p in ("links.repo", "links.note", "sizeBytes"):
                continue
            drift_excluded(node.get(k), t0.get(k), p, diffs)
    elif node != t0:
        diffs.append(path)
    return not diffs


def cmd_validate(_args) -> None:
    publishers = {p.stem for p in (ROOT / "publishers").glob("*.json")}
    if "stand" not in publishers:
        fail("publishers/stand.json is required")
    pub = load(ROOT / "publishers" / "stand.json")
    if pub.get("schema") != 1 or pub.get("class") != "official":
        fail("publishers/stand.json: schema=1 and class=official required")
    plugins_dir = ROOT / "plugins"
    seen = []
    for pdir in sorted(d for d in plugins_dir.iterdir() if d.is_dir()):
        pid = pdir.name
        if not ID_RE.match(pid):
            fail(f"{pid}: invalid id")
        listing_path = pdir / "listing.json"
        if not listing_path.is_file():
            fail(f"{pid}: missing listing.json")
        listing = load(listing_path)
        for key in ("schema", "id", "title", "summary", "description", "kind",
                    "categories", "tags", "publisher", "updatedAt", "status"):
            if key not in listing:
                fail(f"{pid}: listing missing {key}")
        if listing.get("schema") != 1:
            fail(f"{pid}: listing.schema must be 1")
        if listing.get("id") != pid:
            fail(f"{pid}: listing.id mismatch")
        if listing.get("publisher", {}).get("id") not in publishers:
            fail(f"{pid}: unknown publisher")
        if listing.get("status") != "published":
            fail(f"{pid}: T1 publishes status=published only")
        t0_path = T0_LISTINGS_DIR / f"{pid}.json"
        if not t0_path.is_file():
            fail(f"{pid}: no T0 listing at contracts/v1/listings/{pid}.json (drift gate anchor)")
        diffs: list[str] = []
        drift_excluded(listing, load(t0_path), "", diffs)
        if diffs:
            fail(f"{pid}: listing drifted from T0 draft beyond sanctioned fields (links.repo/links.note/sizeBytes): {diffs}")
        releases = sorted((pdir / "releases").glob("*.json"))
        if not releases:
            fail(f"{pid}: no releases/<version>.json")
        for rel_path in releases:
            if not VERSION_RE.match(rel_path.stem):
                fail(f"{rel_path}: invalid version in filename")
            rel = load(rel_path)
            if rel.get("schema") != 1 or rel.get("id") != pid:
                fail(f"{rel_path}: schema/id invalid")
            if rel.get("version") != rel_path.stem:
                fail(f"{rel_path}: version must match filename")
            if "artifacts" in rel or "publishedAt" in rel:
                fail(f"{rel_path}: artifacts/publishedAt are CI-derived — remove from the data record")
            if rel.get("minEngine") is not None or rel.get("manifestSchema") is not None:
                fail(f"{rel_path}: minEngine/manifestSchema must be nested under requires")
            src = rel.get("source") or {}
            if src.get("repo") != "MashiroKai/stand":
                fail(f"{rel_path}: source.repo must be MashiroKai/stand (T1 scope)")
            if not isinstance(src.get("subdir"), str) or not src["subdir"].strip("/"):
                fail(f"{rel_path}: source.subdir required")
            if not SHA40.match(str(src.get("ref", ""))):
                fail(f"{rel_path}: source.ref must be a fixed 40-char commit SHA")
            if rel.get("channel") not in ("stable", "beta"):
                fail(f"{rel_path}: channel must be stable|beta")
            if not isinstance(rel.get("yanked"), bool):
                fail(f"{rel_path}: yanked must be boolean")
            req = rel.get("requires") or {}
            if req.get("manifestSchema") not in MANIFEST_SCHEMAS:
                fail(f"{rel_path}: requires.manifestSchema must be one of {sorted(MANIFEST_SCHEMAS)}")
            if "minEngine" not in req:
                fail(f"{rel_path}: requires.minEngine required (may be null)")
            if req.get("minEngine") != listing.get("minEngine"):
                fail(f"{rel_path}: requires.minEngine {req.get('minEngine')!r} != listing.minEngine {listing.get('minEngine')!r}")
        seen.append(pid)
    golden = FIXTURES_DIR / GOLDEN_ID / "expected.json"
    if not golden.is_file():
        fail(f"missing golden anchor {golden}")
    print(f"[hub] validate OK: {len(seen)} plugin(s): {', '.join(seen)}")


# ── build ──

def cmd_build(args) -> None:
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    (out / "plugins").mkdir(parents=True)
    (out / "zips").mkdir(parents=True)

    plugins = []
    for pdir in sorted(d for d in (ROOT / "plugins").iterdir() if d.is_dir()):
        listing = load(pdir / "listing.json")
        rels = []
        for rel_path in sorted((pdir / "releases").glob("*.json")):
            rel = load(rel_path)
            rel["_path"] = rel_path
            rels.append(rel)
        rels.sort(key=lambda r: version_key(r["version"]), reverse=True)
        plugins.append((pdir.name, listing, rels))

    src_cache: dict[tuple[str, str], Path] = {}
    rows = []
    for pid, listing, rels in plugins:
        latest_rel = rels[0]
        src = latest_rel["source"]
        key = (src["repo"], src["ref"])
        if key not in src_cache:
            src_cache[key] = source_repo(args, src["repo"], src["ref"])
        repo_dir = src_cache[key]
        pkg = export_subdir(repo_dir, src["subdir"], src["ref"])
        manifest = json.loads((pkg / "plugin.json").read_text(encoding="utf-8"))
        if manifest["version"] != latest_rel["version"]:
            fail(f"{pid}: pinned source version {manifest['version']!r} != release {latest_rel['version']!r}")
        validate_package(pid, pkg, manifest, listing)

        digest, file_count = digest_of_dir(pkg)
        zip_bytes = zip_of_dir(pkg)
        if len(zip_bytes) > ZIP_MAX_BYTES:
            fail(f"{pid}: zip exceeds 256MB")
        size = sum(p.stat().st_size for _, p in tree_files(pkg))
        if listing.get("sizeBytes") is not None and listing["sizeBytes"] != size:
            fail(f"{pid}: listing.sizeBytes {listing['sizeBytes']} != pinned-tree size {size} "
                 f"(refresh plugins/{pid}/listing.json)")
        sha256 = hashlib.sha256(zip_bytes).hexdigest()

        # golden self-check (T1 acceptance #4) — applies to the frozen anchor version only
        if pid == GOLDEN_ID and latest_rel["version"] == GOLDEN_VERSION:
            expected = load(FIXTURES_DIR / GOLDEN_ID / "expected.json")
            if digest != expected["digest"]:
                fail(f"golden digest mismatch: got {digest}, expected {expected['digest']}")
            if sha256 != expected["sha256"]:
                print(f"[hub] WARNING: golden zip sha256 differs (content digest matches; "
                      f"contract §6: CI-produced zip bytes are authoritative)\n"
                      f"       got={sha256} fixture={expected['sha256']}")
            else:
                print(f"[hub] golden sha256 match: {sha256}")

        schema_str = "1.1.0" if "1.1.0" in (manifest.get("$schema") or "") else "1.0.0"
        if latest_rel["requires"]["manifestSchema"] != schema_str:
            fail(f"{pid}: release requires.manifestSchema {latest_rel['requires']['manifestSchema']!r} "
                 f"!= pinned plugin.json $schema ({schema_str})")
        # Public read URL is a CONTRACT surface (frozen fixtures / PluginSourceCheck.ossBase) —
        # never derived from upload credentials (release RUNBOOK §7: don't use the
        # credential entry's bucket/endpoint fields).
        url = f"{args.obs_base}/plugins/{pid}/{latest_rel['version']}/{pid}-{latest_rel['version']}.zip"
        versions = []
        for rel in rels:
            versions.append({
                "version": rel["version"],
                "publishedAt": listing["updatedAt"],
                "notesUrl": None,
                "channel": rel.get("channel", "stable"),
                "yanked": bool(rel.get("yanked", False)),
                "requires": {
                    "manifestSchema": rel["requires"]["manifestSchema"],
                    "minEngine": rel["requires"]["minEngine"],
                },
                "artifacts": [{
                    "format": "zip",
                    "sizeBytes": len(zip_bytes),
                    "sha256": sha256,
                    "digest": digest,
                    "url": url,
                }],
            })
        manifest_doc = {"schema": 1, "id": pid, "sequence": args.sequence, "versions": versions}
        # Beta channel static face (T5 #5283 D1): a beta-channel engine derives
        # index-beta.json + <id>/manifest-beta.json (PluginSourceCheck.indexUrls /
        # manifestUrls — A7① one machine one channel). The catalog currently publishes
        # only stable-channel releases, so the beta face serves the same official
        # catalog bytes (task-sanctioned: existing official versions); the version
        # `channel` field keeps the release record's value.
        write_lf(out / "plugins" / pid / "manifest.json", manifest_doc)
        write_lf(out / "plugins" / pid / "manifest-beta.json", manifest_doc)
        shutil.copyfile(ROOT / "plugins" / pid / "listing.json", out / "plugins" / pid / "listing.json")
        (out / "zips" / f"{pid}-{latest_rel['version']}.zip").write_bytes(zip_bytes)

        if pid == GOLDEN_ID and latest_rel["version"] == GOLDEN_VERSION:
            fixture_manifest = load(FIXTURES_DIR / GOLDEN_ID / "manifest.json")
            mine = json.loads(json.dumps(manifest_doc))
            for doc in (mine, fixture_manifest):
                for art in doc["versions"][0]["artifacts"]:
                    art.pop("sizeBytes", None)
                    art.pop("sha256", None)
            if mine != fixture_manifest:
                fail(f"golden manifest shape mismatch vs fixtures/{GOLDEN_ID}/manifest.json "
                     f"(zlib-independent fields differ):\n"
                     f"mine={json.dumps(mine, ensure_ascii=False)[:400]}\n"
                     f"fixture={json.dumps(fixture_manifest, ensure_ascii=False)[:400]}")
            print(f"[hub] golden manifest shape match (artifact sizeBytes/sha256 excluded per §6)")

        rows.append({"id": pid, "version": latest_rel["version"], "packageFiles": file_count,
                     "packageSizeBytes": size, "zipBytes": len(zip_bytes), "sha256": sha256, "digest": digest})
        print(f"[hub] built {pid}@{latest_rel['version']}: files={file_count} zip={len(zip_bytes)} digest={digest[:12]}…")
        shutil.rmtree(pkg, ignore_errors=True)

    index_entries = []
    for pid, listing, rels in plugins:
        index_entries.append({
            "id": pid,
            "latest": rels[0]["version"],
            "sequence": args.sequence,
            "kind": listing["kind"],
            "categories": listing["categories"],
            "tags": listing["tags"],
            "icon": listing.get("icon"),
            "summary": listing["summary"],
            "publisher": listing["publisher"],
        })
    index_entries.sort(key=lambda e: e["id"])
    engines = [listing.get("minEngine") for _, listing, _ in plugins if listing.get("minEngine")]
    index_doc = {
        "schema": 1,
        "sequence": args.sequence,
        "updatedAt": max(listing["updatedAt"] for _, listing, _ in plugins),
        "plugins": index_entries,
    }
    if engines:
        index_doc["minCompatibleEngine"] = min(engines, key=version_key)
    # Beta twin (T5 #5283 D1): byte-identical beta-channel index — see the
    # manifest-beta note in cmd_build.
    write_lf(out / "plugins" / "index.json", index_doc)
    write_lf(out / "plugins" / "index-beta.json", index_doc)
    write_lf(out / "build-table.json", {
        "pinnedRefs": sorted(f"{repo}@{ref}" for repo, ref in src_cache),
        "packages": rows,
    })
    print(f"[hub] dist ready: {out}/plugins (index[-beta] + {len(plugins)} packages × manifest[-beta] + listings), zips: {out}/zips")


# ── upload (Aliyun OSS V1 signature, stdlib only) ──

def oss_put(endpoint: str, bucket: str, key: str, data: bytes, ak: str, sk: str,
            content_type: str = "application/zip") -> tuple[int, str | None]:
    url = f"https://{bucket}.{endpoint}/{key}"
    date = email.utils.formatdate(usegmt=True)
    ct = content_type
    sts = f"PUT\n\n{ct}\n{date}\n/{bucket}/{key}"
    sig = base64.b64encode(hmac.new(sk.encode("utf-8"), sts.encode("utf-8"), hashlib.sha1).digest()).decode()
    req = urllib.request.Request(url, data=data, method="PUT", headers={
        "Date": date, "Content-Type": ct, "Authorization": f"OSS {ak}:{sig}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.status, r.headers.get("ETag")


def cmd_upload(args) -> None:
    zips_dir = Path(args.dist) / "zips"
    ak = os.environ.get("OSS_ACCESS_KEY_ID")
    sk = os.environ.get("OSS_ACCESS_KEY_SECRET")
    if not all([ak, sk]):
        fail("missing OSS credentials — set OSS_ACCESS_KEY_ID/OSS_ACCESS_KEY_SECRET")
    # Release RUNBOOK §7 ruling: bucket/endpoint are fixed infrastructure facts
    # (brand.conf cosBucket + oss-cn-hangzhou), NOT the credential entry's own
    # bucket/endpoint fields — never read them from secrets.
    bucket, endpoint = args.oss_bucket, args.oss_endpoint
    zips = sorted(zips_dir.glob("*.zip"))
    if not zips:
        fail(f"no zips under {zips_dir} — run build first")
    prefix = args.oss_plugins_prefix.strip("/") + "/"
    for zp in zips:
        stem = zp.stem  # <id>-<version>
        m = re.match(r"^(?P<id>[a-z0-9.-]+)-(?P<ver>[0-9][0-9A-Za-z.+-]*)$", stem)
        if not m:
            fail(f"cannot parse id/version from zip name {zp.name}")
        key = f"{prefix}{m['id']}/{m['ver']}/{zp.name}"
        data = zp.read_bytes()
        status, etag = oss_put(endpoint, bucket, key, data, ak, sk)
        if status != 200:
            fail(f"OSS PUT {key} -> HTTP {status}")
        probe = urllib.request.Request(f"https://{bucket}.{endpoint}/{key}", method="HEAD")
        with urllib.request.urlopen(probe, timeout=60) as r:
            clen = int(r.headers.get("Content-Length") or -1)
        if clen != len(data):
            fail(f"OSS HEAD {key}: content-length {clen} != local {len(data)}")
        print(f"[hub] oss ok {key} bytes={len(data)} etag={etag}")

    # Static JSON faces (T5 #5283 D1): the engine read order (PluginSourceCheck
    # §3.2/§3.3) falls back to same-path OSS copies of the index and per-package
    # manifests for BOTH channels — plugins/index[-beta].json and
    # plugins/<id>/manifest[-beta].json. Publish-side double-write, same bytes as
    # the website face. listing.json has no engine read path — site-only.
    plugins_dir = Path(args.dist) / "plugins"
    faces = [plugins_dir / "index.json", plugins_dir / "index-beta.json"]
    for pdir in sorted(p for p in plugins_dir.iterdir() if p.is_dir()):
        faces += [pdir / "manifest.json", pdir / "manifest-beta.json"]
    missing = [str(f) for f in faces if not f.is_file()]
    if missing:
        fail(f"missing static faces under {plugins_dir} — run build first: {missing}")
    for fp in faces:
        key = f"{prefix}{fp.relative_to(plugins_dir).as_posix()}"
        data = fp.read_bytes()
        status, etag = oss_put(endpoint, bucket, key, data, ak, sk, content_type="application/json")
        if status != 200:
            fail(f"OSS PUT {key} -> HTTP {status}")
        probe = urllib.request.Request(f"https://{bucket}.{endpoint}/{key}", method="HEAD")
        with urllib.request.urlopen(probe, timeout=60) as r:
            clen = int(r.headers.get("Content-Length") or -1)
        if clen != len(data):
            fail(f"OSS HEAD {key}: content-length {clen} != local {len(data)}")
        print(f"[hub] oss ok {key} bytes={len(data)} etag={etag}")


# ── publish-website ──

def git(dirpath: Path, *argv: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(["git", "-C", str(dirpath), *argv], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, env=env)


def cmd_publish_website(args) -> None:
    token = os.environ.get("WEBSITE_BOT_TOKEN")
    if not token:
        fail("WEBSITE_BOT_TOKEN missing — refusing to skip publishing (fail loudly per T1 acceptance)")
    dist_plugins = Path(args.dist) / "plugins"
    index = load(dist_plugins / "index.json")
    whitelist = args.path_whitelist.strip("/") + "/"

    tmp = Path(tempfile.mkdtemp(prefix="hub-website-"))
    helper = tmp / "askpass.sh"
    helper.write_bytes(b"#!/bin/sh\nprintf '%s' \"$WEBSITE_BOT_TOKEN\"\n")
    helper.chmod(0o700)
    genv = {"GIT_ASKPASS": str(helper), "GIT_TERMINAL_PROMPT": "0"}
    repo_arg = args.website_repo
    if repo_arg.startswith(("https://", "http://", "git@", "/")) or Path(repo_arg).exists() or "\\" in repo_arg:
        url = repo_arg  # dev/test: local path or explicit URL
    else:
        url = f"https://hub-bot@github.com/{repo_arg}.git"
    work = tmp / "site"
    cloned = git(tmp, "clone", "--depth", "1", "--branch", args.branch, url, str(work), env_extra=genv)
    if cloned.returncode != 0:
        fail(f"clone {args.website_repo} failed:\n{cloned.stdout}")
    print(f"[hub] cloned {args.website_repo}@{args.branch} ({git(work, 'rev-parse', 'HEAD').stdout.strip()[:12]})")

    target = work / args.path_whitelist.strip("/")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist_plugins, target)
    staged = git(work, "add", "-A", "--", args.path_whitelist.strip("/"))
    if staged.returncode != 0:
        fail(f"git add failed:\n{staged.stdout}")
    status = git(work, "status", "--porcelain")
    changed = [ln[3:].strip('"') for ln in status.stdout.splitlines() if ln.strip()]
    if not changed:
        print("[hub] no diff under public/plugins — skip commit")
        return
    offenders = [p for p in changed if not (p == args.path_whitelist.strip("/") or p.startswith(whitelist))]
    if offenders:
        fail(f"path whitelist violation — changes outside {whitelist}: {offenders}")

    fetched = git(work, "fetch", "origin", args.branch, env_extra=genv)
    if fetched.returncode != 0:
        fail(f"fetch failed:\n{fetched.stdout}")
    head = git(work, "rev-parse", "HEAD").stdout.strip()
    origin_head = git(work, "rev-parse", f"origin/{args.branch}").stdout.strip()
    if head != origin_head:
        fail(f"upstream {args.branch} moved during run ({head[:12]} != {origin_head[:12]}); rerun — no rebase, no force")

    table = load(Path(args.dist) / "build-table.json")
    pkgs = " ".join(f"{r['id']}@{r['version']}+{r['sha256'][:12]}" for r in sorted(table["packages"], key=lambda r: r["id"]))
    message = (f"chore(plugins): sync hub catalog @{args.catalog_sha[:7]}\n\n"
               f"source-repo: MashiroKai/stand-plugin-hub\n"
               f"source-commit: {args.catalog_sha}\n"
               f"sequence: {index['sequence']}\n"
               f"packages: {pkgs}\n")
    committed = subprocess.run(
        ["git", "-C", str(work), "-c", f"user.name={COMMITTER[0]}", "-c", f"user.email={COMMITTER[1]}",
         "commit", "-m", message],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, **genv})
    if committed.returncode != 0:
        fail(f"commit failed:\n{committed.stdout}")
    pushed = git(work, "push", "origin", args.branch, env_extra=genv)
    if pushed.returncode != 0:
        fail(f"push failed (non-fast-forward keeps the site safe — resolve upstream and rerun):\n{pushed.stdout}")
    print(f"[hub] website updated: {args.website_repo}@{args.branch} "
          f"{git(work, 'rev-parse', 'HEAD').stdout.strip()[:12]} ({len(changed)} paths)")


def main() -> None:
    ap = argparse.ArgumentParser(description="stand-plugin-hub CI tool (T1)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("validate")
    p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("build")
    p.add_argument("--out", default="dist")
    p.add_argument("--obs-base", default=OBS_BASE_DEFAULT,
                   help="public read base for artifact URLs (contract surface; do not derive from upload secrets)")
    p.add_argument("--local-source-root", default=None,
                   help="dev path: reuse a local git checkout that already contains the pinned refs")
    p.add_argument("--sequence", type=int, default=1,
                   help="catalog publish sequence (bump on future republishes)")
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("upload")
    p.add_argument("--dist", default="dist")
    p.add_argument("--oss-plugins-prefix", default="plugins/")
    p.add_argument("--oss-bucket", default=OSS_HOST_DEFAULT[0])
    p.add_argument("--oss-endpoint", default=OSS_HOST_DEFAULT[1])
    p.set_defaults(fn=cmd_upload)
    p = sub.add_parser("publish-website")
    p.add_argument("--dist", default="dist")
    p.add_argument("--website-repo", required=True)
    p.add_argument("--branch", default="main")
    p.add_argument("--path-whitelist", default="public/plugins")
    p.add_argument("--catalog-sha", required=True)
    p.set_defaults(fn=cmd_publish_website)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
