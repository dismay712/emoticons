#!/usr/bin/env python3
"""同步选中的 BiliEmoji JSON，为每个包生成三种 Artalk 原生清单。

Python 3.10+，仅使用标准库。默认优先 GIF；webp 模式依次选择 WebP/GIF/url。
--offline 使用已保存的源 JSON 和图片；--check 完全离线检查生成结果。
所有图片成功、校验通过后才更新清单；旧图片保留，避免已有评论链接失效。
每包文件位于 packs/<id>/；根 artalk.*.json 仅为可选的绝对 URL 索引。
"""

from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path, PurePosixPath
import re
import string
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ("artalk.github.json", "artalk.cdn.json", "artalk.bilibili.json")
PACK_OUTPUTS = ("github.json", "cdn.json", "bilibili.json")
SCHEMA_VERSION = 2
LAYOUT_VERSION = 2
HEADERS = {
    "User-Agent": "Mozilla/5.0 Emoticons-Artalk-Sync/1.0",
    "Referer": "https://www.bilibili.com/",
    "Accept-Encoding": "identity",
}
IMAGE_EXTS = {".png", ".apng", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico"}
VARIANTS = {"auto", "url", "webp"}
RETRY_CODES = {408, 429, 500, 502, 503, 504}
REGEX_CHARS = dict(zip(r"\^$.*+?{}[]()|", "＼＾＄．＊＋？｛｝［］（）｜"))


class SyncError(Exception):
    """用户可操作的输入、下载或一致性错误。"""


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inside(root, relative):
    path = root / relative
    if not path.resolve().is_relative_to(root.resolve()):
        raise SyncError(f"路径超出仓库范围：{relative}")
    return path


def normalize_url(value):
    if not isinstance(value, str):
        raise SyncError("图片/源文件链接必须是字符串")
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username:
        raise SyncError(f"无效的 HTTP(S) 链接：{value}")
    if parsed.hostname == "github.com" and "/blob/" in parsed.path:
        parts = parsed.path.split("/", 4)
        if len(parts) == 5 and parts[3] == "blob":
            parsed = urlsplit(f"https://raw.githubusercontent.com/{parts[1]}/{parts[2]}/{parts[4]}")
    scheme = "https" if (parsed.hostname or "").endswith(".hdslb.com") else parsed.scheme
    return urlunsplit((scheme, parsed.netloc, quote(parsed.path, safe="/%:@"),
                       quote(parsed.query, safe="=&%+/:?@"), ""))


def validate_repository(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise SyncError("repository 应为 GitHub 用户名/仓库名，例如 dismay712/emoticons")
    return value


def load_config(path, repo=None, ref=None):
    with path.open(encoding="utf-8-sig") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise SyncError("配置文件顶层必须是 JSON 对象")
    config["repository"] = validate_repository(repo or config.get("repository"))
    config["ref"] = ref or config.get("ref", "main")
    if not isinstance(config["ref"], str) or not config["ref"].strip():
        raise SyncError("ref 不能为空")
    config.setdefault("variant", "auto")
    if config["variant"] not in VARIANTS:
        raise SyncError("variant 只能是 auto、url 或 webp")
    config.setdefault("cdn_template", "https://cdn.jsdelivr.net/gh/{repository}@{ref}/{path}")
    if not isinstance(config["cdn_template"], str):
        raise SyncError("cdn_template 必须是 URL 模板字符串")
    allowed = {"repository", "ref", "path", "raw_url"}
    for _, field, spec, conversion in string.Formatter().parse(config["cdn_template"]):
        if field is not None and (field not in allowed or spec or conversion):
            raise SyncError("cdn_template 只支持 {repository}、{ref}、{path}、{raw_url}")
    config.setdefault("max_image_bytes", 20_000_000)
    if type(config["max_image_bytes"]) is not int or config["max_image_bytes"] <= 0:
        raise SyncError("max_image_bytes 必须是正整数")
    upstream = config.setdefault("upstream", {})
    if not isinstance(upstream, dict):
        raise SyncError("upstream 必须是对象")
    upstream.setdefault("repository", "lrhtony/BiliEmoji-cron")
    validate_repository(upstream["repository"])
    upstream.setdefault("ref", "master")
    upstream.setdefault("directory", "list")
    packs = config.get("packs")
    if not isinstance(packs, list) or not packs:
        raise SyncError("packs 必须是非空数组")
    for pack in packs:
        if not isinstance(pack, dict) or bool(pack.get("file")) == bool(pack.get("source")):
            raise SyncError("每个 pack 必须且只能提供 file 或 source")
        if not isinstance(pack.get("file") or pack.get("source"), str):
            raise SyncError("pack.file / pack.source 必须是字符串")
        if pack.get("variant", config["variant"]) not in VARIANTS:
            raise SyncError("pack.variant 只能是 auto、url 或 webp")
        if "name" in pack and (not isinstance(pack["name"], str) or not pack["name"].strip()):
            raise SyncError("pack.name 必须是非空字符串")
    # 在开始任何下载前验证链接模板，避免配置错误导致半途失败。
    hosted_urls(config, "images/1/example.png")
    return config


def hosted_urls(config, relative):
    repository = config["repository"]
    ref = quote(config["ref"], safe="")
    path = quote(relative, safe="/")
    raw = f"https://raw.githubusercontent.com/{repository}/{ref}/{path}"
    accelerated = config["cdn_template"].format(repository=repository, ref=ref, path=path, raw_url=raw)
    accelerated = normalize_url(accelerated)
    if any(character in accelerated for character in '<>"\''):
        raise SyncError("加速地址包含不安全的 HTML 字符")
    return raw, accelerated


def config_fingerprint(config):
    """只记录会改变生成内容或下载约束的配置，保留表情包顺序。"""
    effective = {key: config[key] for key in
                 ("repository", "ref", "variant", "cdn_template", "max_image_bytes")}
    effective["upstream"] = {key: config["upstream"][key] for key in
                             ("repository", "ref", "directory")}
    effective["packs"] = [
        {**{key: pack[key] for key in ("file", "source", "name") if key in pack},
         "variant": pack.get("variant", config["variant"])}
        for pack in config["packs"]
    ]
    return digest_bytes(json.dumps(effective, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode("utf-8"))


def retryable(error):
    if isinstance(error, HTTPError):
        return error.code in RETRY_CODES
    return isinstance(error, (URLError, TimeoutError, ConnectionError, OSError, EOFError, IncompleteRead))


def request(url, timeout=30):
    return urlopen(Request(url, headers=HEADERS), timeout=timeout)


def get_source(url, retries=2):
    for attempt in range(retries + 1):
        try:
            with request(url) as response:
                if response.status != 200:
                    raise SyncError(f"源 JSON 需要 HTTP 200，实际为 {response.status}")
                data = response.read(10_000_001)
                if len(data) > 10_000_000:
                    raise SyncError("单个源 JSON 超过 10 MB 上限")
                return json.loads(data.decode("utf-8-sig"))
        except Exception as error:
            if isinstance(error, HTTPError):
                error.close()
            if attempt == retries or not retryable(error):
                raise
            time.sleep(0.5 * 2 ** attempt)


def source_location(pack, config, root):
    if pack.get("file"):
        upstream = config["upstream"]
        suffix = "/".join((str(upstream["directory"]).strip("/"), pack["file"].lstrip("/")))
        url = f"https://raw.githubusercontent.com/{upstream['repository']}/{quote(str(upstream['ref']), safe='')}/{suffix}"
        return normalize_url(url), None
    source = pack["source"]
    if source.startswith(("http://", "https://", "//")):
        return normalize_url(source), None
    path = Path(source).expanduser()
    path = path if path.is_absolute() else root / path
    return source, path


def previous_manifest(root):
    path = root / "manifest.json"
    if not path.exists():
        return {"packs": []}
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("packs"), list):
        raise SyncError("manifest.json 格式不正确；请检查该文件")
    return data


def group_name(value):
    # Artalk 当前实现会把组名拼入正则表达式，使用全角字形保留可读性。
    text = "".join(REGEX_CHARS.get(c, c) for c in str(value) if ord(c) >= 32)
    return text.strip() or "表情包"


def entry_key(pack_id, text, used_keys):
    """保留可读原名；仅在发生全局冲突时补充包 ID 和最短序号。"""
    base = re.sub(r"[^\w-]+", "_", text, flags=re.UNICODE) or "表情"
    value = base
    if value in used_keys:
        value = f"{base}_{pack_id}"
        ordinal = 2
        while value in used_keys:
            value = f"{base}_{pack_id}_{ordinal}"
            ordinal += 1
    used_keys.add(value)
    return value


def choose_url(entry, variant):
    keys = {"auto": ("gif_url", "url"), "url": ("url",), "webp": ("webp_url", "gif_url", "url")}[variant]
    return next((entry.get(key) for key in keys if entry.get(key)), None)


def prepare_packs(config, root, previous, offline):
    prepared, snapshots = [], {}
    used_ids, used_names, used_keys = set(), set(), set()
    caches = {pack.get("source"): pack for pack in previous["packs"]}
    for selection in config["packs"]:
        source, local = source_location(selection, config, root)
        if local is not None:
            with local.open(encoding="utf-8-sig") as stream:
                data = json.load(stream)
        elif offline:
            cached = caches.get(source)
            if not cached:
                raise SyncError(f"没有源 JSON 快照，不能离线同步：{source}")
            path = inside(root, cached["source_file"])
            if digest_file(path) != cached["source_sha256"]:
                raise SyncError(f"源快照校验失败：{path}")
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        else:
            print(f"读取源 JSON：{selection.get('file') or selection['source']}", flush=True)
            data = get_source(source)
        if not isinstance(data, dict) or not re.fullmatch(r"\d+", str(data.get("id", ""))):
            raise SyncError(f"源 JSON 缺少有效的数字包 id：{source}")
        pack_id = str(data["id"])
        if pack_id in used_ids:
            raise SyncError(f"重复选择了表情包 ID {pack_id}")
        used_ids.add(pack_id)
        name = group_name(selection.get("name") or data.get("text") or f"Bili {pack_id}")
        if name in used_names:
            raise SyncError(f"重复的 Artalk 分组名：{name}；请通过 pack.name 区分")
        used_names.add(name)
        entries = data.get("emote") or []
        if not isinstance(entries, list):
            raise SyncError(f"包 {pack_id} 的 emote 不是数组")
        variant = selection.get("variant", config["variant"])
        pack = {"id": pack_id, "name": name, "source": source,
                "source_file": f"sources/{pack_id}.json", "variant": variant, "items": []}
        snapshots[pack["source_file"]] = json_bytes(data)
        pack["source_sha256"] = digest_bytes(snapshots[pack["source_file"]])
        for index, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                raise SyncError(f"包 {pack_id} 的第 {index} 个 emote 不是对象")
            url = choose_url(entry, variant)
            if not url:
                raise SyncError(f"包 {pack_id} 的第 {index} 个表情没有可用图片链接")
            url = normalize_url(url)
            extension = PurePosixPath(urlsplit(url).path).suffix.lower()
            if extension not in IMAGE_EXTS:
                raise SyncError(f"暂不支持无扩展名或此图片格式：{url}")
            text = str(entry.get("text") or f"表情{index}")
            pack["items"].append({
                "key": entry_key(pack_id, text, used_keys),
                "source_url": url,
                "path": f"images/{pack_id}/{digest_bytes(url.encode())[:24]}{extension}",
            })
        if not entries:
            print(f"提示：{name}（{pack_id}）没有 emote，保留源快照，不生成空分组。", flush=True)
        prepared.append(pack)
    return prepared, snapshots


def image_magic(data):
    return (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith((b"GIF87a", b"GIF89a"))
            or data.startswith(b"\xff\xd8\xff") or data.startswith(b"BM")
            or data.startswith(b"\x00\x00\x01\x00")
            or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
            or (data[4:8] == b"ftyp" and any(x in data[8:32] for x in (b"avif", b"avis"))))


def cached_asset(path, old):
    if not old or not path.is_file() or path.stat().st_size != old.get("size_bytes"):
        return None
    if digest_file(path) != old.get("sha256"):
        return None
    with path.open("rb") as stream:
        if not image_magic(stream.read(32)):
            return None
    return {"size_bytes": old["size_bytes"], "sha256": old["sha256"]}


def download_asset(item, root, old, max_bytes, offline, timeout=30, retries=2):
    target = inside(root, item["path"])
    cached = cached_asset(target, old)
    if cached:
        return "reused", cached
    if offline:
        raise SyncError(f"离线模式下图片缺失或校验失败：{item['path']}")
    partial = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries + 1):
        try:
            with request(item["source_url"], timeout) as response:
                if response.status != 200:
                    raise SyncError(f"完整图片下载需要 HTTP 200，实际为 {response.status}")
                encoding = response.headers.get("Content-Encoding", "identity").lower()
                if encoding not in {"", "identity"}:
                    raise SyncError(f"服务器未返回原始图片编码：{encoding}")
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type and not (content_type.startswith("image/") or content_type in {"application/octet-stream", "binary/octet-stream"}):
                    raise SyncError(f"响应不是图片：{content_type}")
                header = response.headers.get("Content-Length")
                if header is not None and not header.isdigit():
                    raise SyncError("无效的 Content-Length")
                expected = int(header) if header is not None else None
                if expected is not None and (expected <= 0 or expected > max_bytes):
                    raise SyncError(f"图片长度 {expected} 超出允许范围 1..{max_bytes}")
                digest, size, prefix = hashlib.sha256(), 0, b""
                with partial.open("wb") as stream:
                    while chunk := response.read(64 * 1024):
                        size += len(chunk)
                        if size > max_bytes:
                            raise SyncError(f"图片超过 max_image_bytes={max_bytes}")
                        if len(prefix) < 32:
                            prefix = (prefix + chunk)[:32]
                        digest.update(chunk)
                        stream.write(chunk)
                if not image_magic(prefix):
                    raise SyncError("响应内容不是支持的图片，拒绝保存错误页")
                if expected is not None and size != expected:
                    raise EOFError(f"图片不完整：预期 {expected} 字节，实际 {size}")
            os.replace(partial, target)
            return "downloaded", {"size_bytes": size, "sha256": digest.hexdigest()}
        except Exception as error:
            partial.unlink(missing_ok=True)
            if isinstance(error, HTTPError):
                error.close()
            if attempt == retries or not retryable(error):
                raise
            time.sleep(0.5 * 2 ** attempt)
    raise SyncError("下载未完成")


def bounded_map(function, values, workers):
    iterator = iter(values)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()
        for _ in range(workers * 2):
            value = next(iterator, None)
            if value is None:
                break
            pending.append((value, pool.submit(function, value)))
        while pending:
            value, future = pending.popleft()
            try:
                yield value, future.result(), None
            except Exception as error:
                yield value, None, error
            replacement = next(iterator, None)
            if replacement is not None:
                pending.append((replacement, pool.submit(function, replacement)))


def make_documents(config, packs):
    documents = {filename: [] for filename in OUTPUTS}
    for pack in packs:
        if not pack["items"]:
            continue
        groups = [{"name": pack["name"], "type": "image", "items": []} for _ in OUTPUTS]
        for item in pack["items"]:
            raw, accelerated = hosted_urls(config, item["path"])
            for group, url in zip(groups, (raw, accelerated, item["source_url"])):
                group["items"].append({"key": item["key"], "val": url})
        for index, (filename, group) in enumerate(zip(PACK_OUTPUTS, groups)):
            relative = f"packs/{pack['id']}/{filename}"
            documents[relative] = [group]
            raw, accelerated = hosted_urls(config, relative)
            # Bilibili 版本仅图片使用原生 CDN；JSON 默认通过仓库加速地址加载。
            documents[OUTPUTS[index]].append(raw if index == 0 else accelerated)
    return documents


def publish(root, payloads):
    # 先完成所有序列化和临时写入；下载失败不会改动任何正式 JSON。
    with tempfile.TemporaryDirectory(prefix=".sync-", dir=root) as temporary:
        staging = Path(temporary)
        for relative, payload in payloads.items():
            path = staging / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        for relative in payloads:
            destination = inside(root, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / relative, destination)


def sync(config, root, workers=4, offline=False):
    previous = previous_manifest(root)
    packs, snapshots = prepare_packs(config, root, previous, offline)
    old_assets = {item["path"]: item for pack in previous["packs"] for item in pack.get("items", [])}
    assets = {item["path"]: item for pack in packs for item in pack["items"]}
    stats, failures, downloaded = {}, [], 0
    run = lambda item: download_asset(item, root, old_assets.get(item["path"]), config["max_image_bytes"], offline)
    for index, (item, result, error) in enumerate(bounded_map(run, assets.values(), workers), 1):
        if error is not None:
            failures.append(f"{item['path']}: {error}")
        else:
            status, stats[item["path"]] = result
            downloaded += status == "downloaded"
        if index % 20 == 0 or index == len(assets):
            print(f"图片进度 {index}/{len(assets)}；新增 {downloaded}，失败 {len(failures)}", flush=True)
    if failures:
        for failure in failures:
            print(f"失败：{failure}", file=sys.stderr)
        raise SyncError(f"{len(failures)} 张图片失败；保留原有 Artalk 清单，不发布新清单")
    for pack in packs:
        for item in pack["items"]:
            item.update(stats[item["path"]])
    manifest = {"schema_version": SCHEMA_VERSION, "layout_version": LAYOUT_VERSION,
                "config_sha256": config_fingerprint(config),
                "repository": config["repository"], "ref": config["ref"],
                "cdn_template": config["cdn_template"], "packs": packs,
                "total_images": len(assets), "total_bytes": sum(value["size_bytes"] for value in stats.values())}
    documents = make_documents(config, packs)
    payloads = dict(snapshots)
    payloads.update({name: json_bytes(data) for name, data in documents.items()})
    payloads["manifest.json"] = json_bytes(manifest)
    publish(root, payloads)
    check(config, root)
    total = manifest["total_bytes"]
    print(f"完成：{sum(bool(pack['items']) for pack in packs)} 个分组，{len(assets)} 个图片文件，{total:,} 字节（{total / 2**20:.2f} MiB）。")
    all_images = sum(path.stat().st_size for path in (root / "images").rglob("*") if path.is_file() and not path.name.endswith(".part"))
    if all_images > 150_000_000:
        print("提示：保留的图片累计超过 150 MB；jsDelivr 默认包体积限制可能影响加速，请改用合适的 CDN 或拆分仓库。", file=sys.stderr)
    return manifest


def check(config, root):
    manifest = previous_manifest(root)
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("layout_version") != LAYOUT_VERSION:
        raise SyncError("manifest.json 尚未使用当前单包清单布局；请先运行同步（旧版可用 --offline 升级）")
    if manifest.get("config_sha256") != config_fingerprint(config):
        raise SyncError("当前配置与生成清单时不同；请重新同步（已有快照可使用 --offline）")
    for key in ("repository", "ref", "cdn_template"):
        if manifest.get(key) != config[key]:
            raise SyncError(f"manifest.json 的 {key} 与当前配置不同，请重新生成清单")
    seen_groups, seen_keys, assets = set(), set(), {}
    for pack in manifest["packs"]:
        if pack["name"] != group_name(pack["name"]) or pack["name"] in seen_groups:
            raise SyncError("分组名称不安全或重复")
        seen_groups.add(pack["name"])
        source_path = inside(root, pack["source_file"])
        if digest_file(source_path) != pack["source_sha256"]:
            raise SyncError(f"源 JSON 校验失败：{pack['source_file']}")
        for item in pack["items"]:
            key = item["key"]
            if not isinstance(key, str) or not key or any(not (c.isalnum() or c in "_-") for c in key) or key in seen_keys:
                raise SyncError(f"表情 key 不安全或重复：{key}")
            seen_keys.add(key)
            if not item["path"].startswith(f"images/{pack['id']}/"):
                raise SyncError(f"图片路径不属于对应表情包：{item['path']}")
            target = inside(root, item["path"])
            if item["source_url"] != normalize_url(item["source_url"]):
                raise SyncError("图片原始链接不是规范 HTTP(S) 地址")
            if item["path"] not in assets:
                if not cached_asset(target, item):
                    raise SyncError(f"图片缺失、大小或 SHA-256 不匹配：{item['path']}")
                assets[item["path"]] = item
            elif any(assets[item["path"]][field] != item[field] for field in ("size_bytes", "sha256", "source_url")):
                raise SyncError(f"同一图片的记录不一致：{item['path']}")
    if manifest["total_images"] != len(assets) or manifest["total_bytes"] != sum(item["size_bytes"] for item in assets.values()):
        raise SyncError("manifest.json 的总数量或体积不一致")
    for filename, expected in make_documents(config, manifest["packs"]).items():
        with (root / filename).open(encoding="utf-8") as stream:
            if json.load(stream) != expected:
                raise SyncError(f"{filename} 与对应图片、分组或链接不一致")
    print("校验通过：各包的三种 Artalk 清单、根索引、原始快照和本地图片一致。", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "config.json", help="配置文件路径，默认仓库根目录 config.json")
    parser.add_argument("--repo", help="覆盖 GitHub 用户名/仓库名，适合 Fork 和 Actions")
    parser.add_argument("--ref", help="覆盖 GitHub 分支或版本，默认取配置")
    parser.add_argument("--workers", type=int, default=4, help="并发下载数，默认4，范围1..16")
    parser.add_argument("--offline", action="store_true", help="用已保存源 JSON 和图片重新生成，不请求网络")
    parser.add_argument("--check", action="store_true", help="只校验各包清单、根索引及全部本地图片，不请求网络")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("workers 必须在1..16之间")
    path = args.config.expanduser().resolve()
    config = load_config(path, args.repo, args.ref)
    if args.check:
        check(config, path.parent)
    else:
        sync(config, path.parent, args.workers, args.offline)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已中断。正式清单仅在全部图片成功后更新；可以重新运行。", file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        print(f"错误：{error}", file=sys.stderr)
        raise SystemExit(1)
