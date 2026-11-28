#!/usr/bin/env python3
"""Build deterministic, per-source-JSON emoji contact sheets and a Pages catalog.

Persistent state and completed WebP files belong in the preview-data branch.
The thumbnail cache is optional: losing it never invalidates a completed pack.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import IncompleteRead
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import warnings

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

try:
    from . import sync
except ImportError:
    import sync

SCHEMA_VERSION = 1
# Bump deliberately when a visual or URL-selection change requires rebuilding.
RENDERER_VERSION = 1
THUMB_SIZE = 96
THUMB_VERSION = "thumb-96-v1"
MAX_IMAGE_BYTES = 20_000_000
MAX_IMAGE_PIXELS = 16_000_000
MAX_SITE_BYTES = 950_000_000
MAX_STATE_BYTES = 50_000_000
ALLOWED_IMAGE_DOMAINS = ("hdslb.com", "biliimg.com", "bilivideo.com", "bilibili.com", "biligame.com")
PACK_KEY = re.compile(r"[0-9]+(?:-[0-9a-f]{8})?")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
NETWORK = threading.local()


class PreviewError(Exception):
    """An input, rendering, or publication consistency error."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_path(root, relative):
    root = Path(root)
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise PreviewError(f"Path escapes its output directory: {relative}")
    return path


def write_bytes(path, data):
    """Atomically write only when the bytes really change."""
    path = Path(path)
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return True


def write_json(path, data):
    return write_bytes(path, canonical(data) + b"\n")


def read_json(path, max_bytes=MAX_STATE_BYTES):
    path = Path(path)
    if path.stat().st_size > max_bytes:
        raise PreviewError(f"JSON exceeds size limit: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise PreviewError(f"Invalid JSON: {path}: {error}") from error


def load_state(directory):
    path = Path(directory) / "state.json"
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "packs": {}}
    state = read_json(path)
    if (not isinstance(state, dict) or state.get("schema_version") != SCHEMA_VERSION
            or not isinstance(state.get("packs"), dict)):
        raise PreviewError("Unrecognized preview state; do not silently rebuild the whole catalog")
    for key, record in state["packs"].items():
        if not PACK_KEY.fullmatch(key) or not isinstance(record, dict):
            raise PreviewError("Invalid pack key or record in preview state")
    return state


def load_inputs(root):
    root = Path(root)
    config = sync.load_config(root / "config.json")
    manifest = read_json(root / "manifest.json")
    if manifest.get("schema_version") != 3:
        raise PreviewError("Run scripts/sync.py to create the full schema-3 catalog first")
    if manifest.get("config_sha256") != sync.config_fingerprint(config):
        raise PreviewError("config.json differs from the synced manifest; run scripts/sync.py first")
    catalog, _ = sync.load_upstream_catalog(config, root, manifest, offline=True)
    records = sync.catalog_records(catalog)
    return config, manifest, records


def valid_preview(directory, record, expected_key):
    if not isinstance(record, dict):
        return False
    relative = f"previews/{expected_key}.webp"
    if record.get("preview_path") != relative:
        return False
    expected = record.get("preview_sha256")
    if (not isinstance(expected, str) or not HEX_DIGEST.fullmatch(expected)
            or not isinstance(record.get("source_hash"), str)
            or not HEX_DIGEST.fullmatch(record["source_hash"])
            or type(record.get("preview_bytes")) is not int or record["preview_bytes"] <= 0):
        return False
    try:
        path = safe_path(directory, relative)
        return (path.is_file() and path.stat().st_size == record["preview_bytes"]
                and file_hash(path) == expected)
    except (OSError, PreviewError):
        return False


def site_fingerprint(directory):
    directory = Path(directory)
    if not directory.is_dir():
        raise PreviewError(f"Website source directory is missing: {directory}")
    entries = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise PreviewError(f"Website source cannot contain symlinks: {path}")
        if path.is_file():
            entries.append([path.relative_to(directory).as_posix(), file_hash(path)])
    return sha256(canonical(entries))


def build_plan(root, state_dir, plan_path, shards=16, force=False, only_packs=None, site_dir=None):
    if not 1 <= shards <= 64:
        raise PreviewError("shards must be between 1 and 64")
    root, state_dir = Path(root), Path(state_dir)
    config, manifest, records = load_inputs(root)
    previous = load_state(state_dir)
    selected = {pack["pack_key"] for pack in manifest.get("packs", [])}
    names = {pack["pack_key"]: pack["name"] for pack in manifest.get("native_packs", [])}
    only = set(only_packs or [])
    if only:
        known = {row["pack_key"] for row in records}
        if only - known:
            raise PreviewError("Unknown --only-pack: " + ", ".join(sorted(only - known)))
        if set(previous["packs"]) - only:
            raise PreviewError("--only-pack requires a separate state directory; existing state has other packs")
        records = [row for row in records if row["pack_key"] in only]
    packs, changed, empty = [], [], 0
    for row in records:
        key = row["pack_key"]
        if not PACK_KEY.fullmatch(key):
            raise PreviewError(f"Unsafe pack key: {key}")
        _, entries = sync.source_data(row["data"], row["file"])
        if not entries:
            empty += 1
            continue
        native_path = f"packs/{key}/bilibili.json"
        _, native_url = sync.hosted_urls(config, native_path)
        github_url, _ = sync.hosted_urls(config, f"packs/{key}/github.json")
        _, cdn_url = sync.hosted_urls(config, f"packs/{key}/cdn.json")
        upstream = config["upstream"]
        source_url = (f"https://github.com/{upstream['repository']}/blob/"
                      f"{quote(upstream['ref'], safe='')}/"
                      f"{quote(upstream['directory'] + '/' + row['file'], safe='/')}")
        pack = {
            "id": row["id"], "pack_key": key, "name": names.get(key) or row["data"].get("text") or f"Bili {row['id']}",
            "count": len(entries), "source_file": row["file"],
            "source_hash": sha256(canonical(row["data"])),
            "mirrored": key in selected,
            "links": {"bilibili": native_url, "cdn": cdn_url if key in selected else None,
                      "github": github_url if key in selected else None, "source": source_url},
            "shard": int(hashlib.sha256(key.encode()).hexdigest()[:16], 16) % shards,
        }
        old = previous["packs"].get(key)
        pack["changed"] = bool(force or not old or old.get("source_hash") != pack["source_hash"]
                               or old.get("renderer_version") != RENDERER_VERSION
                               or not valid_preview(state_dir, old, key))
        packs.append(pack)
        if pack["changed"]:
            changed.append(pack)
    metadata = [{key: value for key, value in pack.items() if key not in ("changed", "shard")} for pack in packs]
    metadata_hash = sha256(canonical({"repository": config["repository"], "ref": config["ref"], "packs": metadata,
                                     "empty_count": empty}))
    source_site = Path(site_dir) if site_dir else root / "site"
    site_hash = site_fingerprint(source_site)
    matrix = []
    for shard in sorted({pack["shard"] for pack in changed}):
        digest = sha256(canonical({
            "renderer": RENDERER_VERSION,
            "packs": [[pack["pack_key"], pack["source_hash"]] for pack in changed if pack["shard"] == shard],
        }))
        matrix.append({"shard": shard, "cache_key": digest})
    plan = {
        "schema_version": SCHEMA_VERSION, "renderer_version": RENDERER_VERSION,
        "repository": config["repository"], "ref": config["ref"], "shards": shards,
        "matrix": {"include": matrix}, "changed_count": len(changed),
        "needs_publish": bool(changed or previous.get("metadata_hash") != metadata_hash
                              or previous.get("site_hash") != site_hash
                              or not (state_dir / "catalog.json").exists()),
        "metadata_hash": metadata_hash, "site_hash": site_hash,
        "empty_count": empty, "packs": packs,
    }
    write_json(plan_path, plan)
    return plan


def load_plan(path):
    plan = read_json(path)
    if (not isinstance(plan, dict) or plan.get("schema_version") != SCHEMA_VERSION
            or plan.get("renderer_version") != RENDERER_VERSION
            or not isinstance(plan.get("packs"), list)):
        raise PreviewError("Invalid or unsupported preview plan")
    seen = set()
    for pack in plan["packs"]:
        key = pack.get("pack_key")
        if (not isinstance(key, str) or not PACK_KEY.fullmatch(key) or key in seen
                or not isinstance(pack.get("source_hash"), str)
                or not HEX_DIGEST.fullmatch(pack["source_hash"])):
            raise PreviewError("Invalid or duplicate pack in preview plan")
        seen.add(key)
    return plan


def image_url(value):
    try:
        url = sync.normalize_url(value)
        parsed = urlsplit(url)
        port = parsed.port
    except (sync.SyncError, ValueError) as error:
        raise PreviewError("Invalid image URL") from error
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or port not in (None, 443)
            or not any(host == domain or host.endswith("." + domain) for domain in ALLOWED_IMAGE_DOMAINS)):
        raise PreviewError(f"Preview images must use a Bilibili HTTPS image host: {url}")
    return url


class ImageRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return super().redirect_request(request, fp, code, msg, headers, image_url(newurl))


def download_opener():
    if not hasattr(NETWORK, "opener"):
        NETWORK.opener = build_opener(ImageRedirects())
    return NETWORK.opener


def download_bytes(url, timeout=20, retries=2):
    url = image_url(url)
    opener = download_opener()
    headers = {"User-Agent": "Emoticons-Preview/1.0", "Accept-Encoding": "identity"}
    for attempt in range(retries + 1):
        try:
            with opener.open(Request(url, headers=headers), timeout=timeout) as response:
                if response.status != 200:
                    raise PreviewError(f"Image returned HTTP {response.status}")
                declared = response.headers.get("Content-Length")
                expected = int(declared) if declared is not None else None
                if expected is not None and not 0 < expected <= MAX_IMAGE_BYTES:
                    raise PreviewError("Image Content-Length exceeds the allowed size")
                blocks, total = [], 0
                while True:
                    block = response.read(64 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > MAX_IMAGE_BYTES:
                        raise PreviewError("Image exceeds the allowed size")
                    blocks.append(block)
                if expected is not None and total != expected:
                    raise PreviewError("Incomplete image response")
                if not total:
                    raise PreviewError("Empty image response")
                return b"".join(blocks)
        except (HTTPError, URLError, TimeoutError, ConnectionError, OSError, IncompleteRead) as error:
            retry = not isinstance(error, HTTPError) or error.code in sync.RETRY_CODES
            if attempt == retries or not retry:
                raise PreviewError(f"Could not download image: {error}") from error
            time.sleep(0.5 * (2 ** attempt))
    raise PreviewError("Could not download image")


def make_thumbnail(data):
    if len(data) > MAX_IMAGE_BYTES:
        raise PreviewError("Image exceeds the allowed size")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.width * original.height > MAX_IMAGE_PIXELS:
                    raise PreviewError("Image pixel dimensions exceed the allowed size")
                # The first decoded frame is sufficient for a static overview.
                original.seek(0)
                original.load()
                image = ImageOps.exif_transpose(original).convert("RGBA")
                image.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
                thumbnail = Image.new("RGBA", (THUMB_SIZE, THUMB_SIZE), (0, 0, 0, 0))
                thumbnail.alpha_composite(image, ((THUMB_SIZE - image.width) // 2,
                                                  (THUMB_SIZE - image.height) // 2))
                return thumbnail
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as error:
        raise PreviewError(f"Image could not be decoded safely: {error}") from error


def existing_images(root, manifest):
    result = {}
    for pack in manifest.get("packs", []):
        for item in pack.get("items", []):
            if all(isinstance(item.get(field), str) for field in ("source_url", "path", "sha256")):
                result[sync.normalize_url(item["source_url"])] = item
    return result


def load_thumbnail(url, cache_dir, root, local_images):
    url = image_url(url)
    cache = Path(cache_dir) / THUMB_VERSION / (sha256(url.encode()) + ".png")
    if cache.exists():
        try:
            with Image.open(cache) as image:
                if image.format != "PNG" or image.size != (THUMB_SIZE, THUMB_SIZE):
                    raise PreviewError("Invalid thumbnail cache dimensions")
                image.load()
                return image.convert("RGBA")
        except (OSError, ValueError, PreviewError):
            cache.unlink(missing_ok=True)
    data = None
    old = local_images.get(url)
    if old:
        try:
            path = safe_path(root, old["path"])
            if path.stat().st_size <= MAX_IMAGE_BYTES and file_hash(path) == old["sha256"]:
                data = path.read_bytes()
        except (OSError, PreviewError):
            pass
    if data is None:
        data = download_bytes(url)
    thumbnail = make_thumbnail(data)
    buffer = io.BytesIO()
    thumbnail.save(buffer, "PNG", compress_level=6)
    write_bytes(cache, buffer.getvalue())
    return thumbnail


def contact_sheet(pack, thumbnails):
    count = len(thumbnails)
    if not count:
        raise PreviewError("Cannot render an empty pack")
    columns = min(8, count)
    tile_w, tile_h, gap, outer, header = 112, 124, 8, 20, 38
    while math.ceil(count / columns) * (tile_h + gap) + outer * 2 + header > 16000:
        columns += 1
        if columns > 32:
            raise PreviewError("Pack is too large for a single safe WebP contact sheet")
    rows = math.ceil(count / columns)
    width = outer * 2 + columns * tile_w + (columns - 1) * gap
    height = outer * 2 + header + rows * tile_h + (rows - 1) * gap
    if width * height > 32_000_000:
        raise PreviewError("Contact sheet exceeds the canvas pixel limit")
    canvas = Image.new("RGB", (width, height), "#f3f6fc")
    draw = ImageDraw.Draw(canvas)
    title_font = ImageFont.load_default(size=17)
    number_font = ImageFont.load_default(size=14)
    draw.text((outer, outer), f"PACK {pack['id']}  /  {count} EMOJI",
              font=title_font, fill="#34425c")
    for index, thumbnail in enumerate(thumbnails):
        x = outer + (index % columns) * (tile_w + gap)
        y = outer + header + (index // columns) * (tile_h + gap)
        draw.rounded_rectangle((x, y, x + tile_w - 1, y + tile_h - 1),
                               radius=10, fill="#ffffff", outline="#dce5f1", width=1)
        canvas.paste(thumbnail, (x + (tile_w - THUMB_SIZE) // 2, y + 6), thumbnail)
        label = str(index + 1)
        draw.text((x + tile_w // 2, y + 104), label, anchor="mt",
                  font=number_font, fill="#63718a")
    result = io.BytesIO()
    canvas.save(result, "WEBP", quality=82, method=5)
    return result.getvalue(), width, height


def render_shard(root, plan_path, shard, cache_dir, output, workers=6):
    if not 1 <= workers <= 32:
        raise PreviewError("workers must be between 1 and 32")
    root, output = Path(root), Path(output)
    plan = load_plan(plan_path)
    config, manifest, records = load_inputs(root)
    if config["repository"] != plan["repository"] or config["ref"] != plan["ref"]:
        raise PreviewError("The repository configuration differs from the planned snapshot")
    by_key = {record["pack_key"]: record for record in records}
    local_images = existing_images(root, manifest)
    successful, failed = [], []
    result = {"schema_version": SCHEMA_VERSION, "renderer_version": RENDERER_VERSION,
              "shard": shard, "successful": successful, "failed": failed}
    write_json(output / "result.json", result)
    targets = [pack for pack in plan["packs"] if pack["changed"] and pack["shard"] == shard]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for ordinal, pack in enumerate(targets, 1):
            key = pack["pack_key"]
            try:
                source = by_key.get(key)
                if not source or sha256(canonical(source["data"])) != pack["source_hash"]:
                    raise PreviewError("The pack changed after planning; rebuild the plan")
                _, entries = sync.source_data(source["data"], source["file"])
                urls = []
                for entry in entries:
                    value = entry.get("url") or entry.get("webp_url") or entry.get("gif_url")
                    if not value:
                        raise PreviewError("An emoji has no usable image URL")
                    urls.append(image_url(value))
                futures = {url: executor.submit(load_thumbnail, url, cache_dir, root, local_images)
                           for url in dict.fromkeys(urls)}
                decoded, errors = {}, []
                for url, future in futures.items():
                    try:
                        decoded[url] = future.result()
                    except Exception as error:
                        errors.append(str(error))
                if errors:
                    raise PreviewError(f"{len(errors)} image(s) unavailable: {errors[0]}")
                content, width, height = contact_sheet(pack, [decoded[url] for url in urls])
                relative = f"previews/{key}.webp"
                write_bytes(safe_path(output, relative), content)
                successful.append({
                    "pack_key": key, "source_hash": pack["source_hash"],
                    "renderer_version": RENDERER_VERSION, "preview_path": relative,
                    "preview_sha256": sha256(content), "preview_bytes": len(content),
                    "width": width, "height": height,
                })
                print(f"[{shard}:{ordinal}/{len(targets)}] {key}: {len(urls)} emoji, {len(content)} bytes", flush=True)
            except Exception as error:
                failed.append({"pack_key": key, "error": str(error)[:1000]})
                print(f"[{shard}:{ordinal}/{len(targets)}] {key}: retained for retry: {error}", flush=True)
            finally:
                # An interrupted long shard still exposes its completed packs.
                write_json(output / "result.json", result)
    return result


def collect_results(directory, plan):
    directory = Path(directory)
    expected = {pack["pack_key"]: pack for pack in plan["packs"] if pack["changed"]}
    successful, failed = {}, {}
    paths = sorted(directory.rglob("result.json")) if directory.exists() else []
    for path in paths:
        data = read_json(path)
        if (data.get("schema_version") != SCHEMA_VERSION
                or data.get("renderer_version") != RENDERER_VERSION):
            raise PreviewError(f"Unsupported shard result: {path}")
        for record in data.get("successful", []):
            key = record.get("pack_key")
            pack = expected.get(key)
            if (not pack or key in successful or key in failed
                    or pack["shard"] != data.get("shard")
                    or record.get("source_hash") != pack["source_hash"]
                    or record.get("renderer_version") != RENDERER_VERSION):
                raise PreviewError(f"Unexpected or duplicate success in {path}: {key}")
            if not valid_preview(path.parent, record, key):
                raise PreviewError(f"Shard preview checksum mismatch: {key}")
            successful[key] = (record, path.parent)
        for record in data.get("failed", []):
            key = record.get("pack_key")
            pack = expected.get(key)
            if (not pack or key in successful or key in failed or pack["shard"] != data.get("shard")):
                raise PreviewError(f"Unexpected or duplicate failure in {path}: {key}")
            failed[key] = str(record.get("error") or "Unknown rendering error")[:1000]
    for key in expected.keys() - successful.keys() - failed.keys():
        failed[key] = "No successful shard result was received; retry on the next run"
    return successful, failed


def assemble(root, plan_path, state_dir, results_dir, site_dir, output, max_site_bytes=MAX_SITE_BYTES):
    root, state_dir, site_dir, output = map(Path, (root, state_dir, site_dir, output))
    if (output.is_symlink() or output.resolve() == root.resolve()
            or output.resolve().is_relative_to(state_dir.resolve())
            or output.resolve().is_relative_to(site_dir.resolve())
            or state_dir.resolve().is_relative_to(output.resolve())
            or site_dir.resolve().is_relative_to(output.resolve())):
        raise PreviewError("Refusing to replace an unsafe output directory")
    plan = load_plan(plan_path)
    if site_fingerprint(site_dir) != plan["site_hash"]:
        raise PreviewError("Website source changed after planning")
    if not (site_dir / "index.html").is_file():
        raise PreviewError("Website source must include index.html")
    previous = load_state(state_dir)
    successes, failures = collect_results(results_dir, plan)
    new_records, pending_payloads, public = {}, {}, []
    changed_files = 0
    for pack in plan["packs"]:
        key = pack["pack_key"]
        old = previous["packs"].get(key)
        record = None
        if key in successes:
            record, directory = successes[key]
            record = dict(record)
            pending_payloads[record["preview_path"]] = safe_path(directory, record["preview_path"]).read_bytes()
        elif valid_preview(state_dir, old, key):
            record = dict(old)
        if record:
            current = (record["source_hash"] == pack["source_hash"]
                       and record.get("renderer_version") == RENDERER_VERSION)
            # A failed forced redraw does not invalidate an already verified
            # image for exactly this source and renderer version.
            status = "ready" if current else "stale"
            image = record["preview_path"] + "?v=" + record["preview_sha256"][:12]
            new_records[key] = record
        else:
            status, image = "pending", None
        public.append({
            field: pack[field] for field in ("id", "pack_key", "name", "count", "source_file", "mirrored", "links")
        } | {"preview": image, "status": status})
    stats = {
        "total_packs": len(public),
        "ready_packs": sum(pack["status"] == "ready" for pack in public),
        "pending_packs": sum(pack["status"] == "pending" for pack in public),
        "stale_packs": sum(pack["status"] == "stale" for pack in public),
        "total_emoticons": sum(pack["count"] for pack in public),
        "mirrored_packs": sum(pack["mirrored"] for pack in public),
        "empty_packs": plan.get("empty_count", 0),
    }
    catalog = {"schema_version": SCHEMA_VERSION, "repository": plan["repository"], "stats": stats, "packs": public}
    state = {
        "schema_version": SCHEMA_VERSION, "renderer_version": RENDERER_VERSION,
        "metadata_hash": plan["metadata_hash"], "site_hash": plan["site_hash"],
        "packs": new_records,
    }
    # Validate size before mutating persistent state or replacing the deployed directory.
    static_files = [path for path in site_dir.rglob("*") if path.is_file()]
    static_paths = {path.relative_to(site_dir).as_posix() for path in static_files}
    if "catalog.json" in static_paths or any(path == "previews" or path.startswith("previews/") for path in static_paths):
        raise PreviewError("site/ must not contain generated catalog.json or previews")
    site_bytes = sum(path.stat().st_size for path in static_files) + len(canonical(catalog)) + 1
    site_bytes += sum(record["preview_bytes"] for record in new_records.values())
    if site_bytes > max_site_bytes:
        raise PreviewError(f"Pages output would be {site_bytes} bytes, above the {max_site_bytes} byte limit")
    for relative, content in pending_payloads.items():
        changed_files += write_bytes(safe_path(state_dir, relative), content)
    changed_files += write_json(state_dir / "state.json", state)
    changed_files += write_json(state_dir / "catalog.json", catalog)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".preview-site-", dir=output.parent))
    try:
        for path in static_files:
            relative = path.relative_to(site_dir)
            target = safe_path(temporary, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        write_json(temporary / "catalog.json", catalog)
        write_bytes(temporary / ".nojekyll", b"")
        for record in new_records.values():
            target = safe_path(temporary, record["preview_path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_path(state_dir, record["preview_path"]), target)
        if output.exists():
            if output.is_symlink() or output.resolve() in {root.resolve(), state_dir.resolve(), site_dir.resolve()}:
                raise PreviewError("Refusing to replace an unsafe output directory")
            shutil.rmtree(output)
        os.replace(temporary, output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    summary = stats | {
        "failed_packs": len(failures), "rendered_packs": len(successes),
        "changed_files": changed_files, "site_bytes": site_bytes,
        "failures": [{"pack_key": key, "error": failures[key]} for key in sorted(failures)],
    }
    write_json(output.parent / "build-summary.json", summary)
    return summary


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="Plan only new, changed, missing or damaged previews")
    plan.add_argument("--root", type=Path, default=Path("."))
    plan.add_argument("--state-dir", type=Path, default=Path(".preview-data"))
    plan.add_argument("--plan", type=Path, default=Path(".preview-plan.json"))
    plan.add_argument("--site-dir", type=Path)
    plan.add_argument("--shards", type=int, default=16)
    plan.add_argument("--force", action="store_true")
    plan.add_argument("--only-pack", action="append", default=[])
    render = commands.add_parser("render", help="Render the changed packs assigned to one shard")
    render.add_argument("--root", type=Path, default=Path("."))
    render.add_argument("--plan", type=Path, default=Path(".preview-plan.json"))
    render.add_argument("--shard", type=int, required=True)
    render.add_argument("--cache-dir", type=Path, default=Path(".cache/preview-thumbs"))
    render.add_argument("--output", type=Path, default=Path(".preview-shard"))
    render.add_argument("--workers", type=int, default=6)
    final = commands.add_parser("assemble", help="Persist successes and assemble the complete Pages directory")
    final.add_argument("--root", type=Path, default=Path("."))
    final.add_argument("--plan", type=Path, default=Path(".preview-plan.json"))
    final.add_argument("--state-dir", type=Path, default=Path(".preview-data"))
    final.add_argument("--results-dir", type=Path, default=Path(".preview-results"))
    final.add_argument("--site-dir", type=Path, default=Path("site"))
    final.add_argument("--output", type=Path, default=Path("_site"))
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "plan":
            data = build_plan(args.root, args.state_dir, args.plan, args.shards,
                              args.force, args.only_pack, args.site_dir)
            summary = {key: data[key] for key in ("changed_count", "needs_publish", "matrix", "empty_count")}
        elif args.command == "render":
            data = render_shard(args.root, args.plan, args.shard, args.cache_dir, args.output, args.workers)
            summary = {"shard": args.shard, "successful": len(data["successful"]), "failed": len(data["failed"])}
        else:
            summary = assemble(args.root, args.plan, args.state_dir, args.results_dir, args.site_dir, args.output)
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
        return 0
    except (PreviewError, sync.SyncError, OSError, ValueError, KeyError) as error:
        print(f"Preview error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
