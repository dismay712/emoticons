#!/usr/bin/env python3
"""转换上游全部 BiliEmoji JSON，并为选中的包下载仓库图片。

Python 3.10+，仅使用标准库。默认优先 GIF；webp 模式依次选择 WebP/GIF/url。
全部上游包生成原生 Bilibili 清单；只有 config.packs 中的包下载图片。
首次联网取得完整上游目录快照后，--offline 和 --check 均不请求网络。
所有图片成功、校验通过后才更新清单；旧图片保留，避免已有评论链接失效。
每包文件位于 packs/<id>/；根 artalk.*.json 仅为可选的绝对 URL 索引。
"""

from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
from http.client import IncompleteRead
import io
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
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ("artalk.github.json", "artalk.cdn.json", "artalk.bilibili.json")
PACK_OUTPUTS = ("github.json", "cdn.json", "bilibili.json")
SCHEMA_VERSION = 3
LAYOUT_VERSION = 3
CATALOG_FILE = "sources/upstream.json.gz"
MAX_ARCHIVE_BYTES = 100_000_000
MAX_CATALOG_BYTES = 256_000_000
HEADERS = {
    "User-Agent": "Mozilla/5.0 Emoticons-Artalk-Sync/1.0",
    "Referer": "https://www.bilibili.com/",
    "Accept-Encoding": "identity",
}
IMAGE_EXTS = {".png", ".apng", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico"}
VARIANTS = {"auto", "url", "webp"}
RETRY_CODES = {408, 429, 500, 502, 503, 504}
MAX_GITHUB_WAIT = 300  # 单次最长等待 5 分钟，为后续下载和校验留出时间。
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
    if not isinstance(packs, list):
        raise SyncError("packs 必须是数组；空数组表示只生成全部原生 Bilibili 清单")
    if not isinstance(upstream["ref"], str) or not upstream["ref"].strip():
        raise SyncError("upstream.ref 不能为空")
    directory = upstream["directory"]
    if (not isinstance(directory, str) or not directory or directory.startswith("/")
            or any(part in {".", "..", ""} for part in directory.split("/"))):
        raise SyncError("upstream.directory 必须是有效的仓库相对目录")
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


def request(url, timeout=30, *, github_api=False):
    req = Request(url, headers=HEADERS)
    if github_api:
        if req.type != "https" or req.host != "api.github.com":
            raise SyncError("GitHub API 请求必须指向 https://api.github.com")
        if token := os.environ.get("GITHUB_TOKEN"):
            # 不把令牌写入共享 HEADERS，也不转发给重定向目标。
            req.add_unredirected_header("Authorization", f"Bearer {token}")
    return urlopen(req, timeout=timeout)


def github_rate_limit_delay(error, attempt):
    """只重试限流响应，普通权限错误直接报告。"""
    headers = error.headers or {}
    after = headers.get("Retry-After", "")
    exhausted = headers.get("X-RateLimit-Remaining") == "0"
    if (error.code == 403 and not exhausted and not after
            and "rate limit" not in str(error.reason).lower()
            and b"rate limit" not in error.read(4096).lower()):
        return None
    delays = [int(after)] if after.isdigit() else []
    reset = headers.get("X-RateLimit-Reset", "")
    if exhausted and reset.isdigit():
        delays.append(int(reset) - int(time.time()) + 1)
    return max(1, max(delays, default=60 * 2 ** attempt))


def get_source(url, retries=2, *, github_api=False):
    for attempt in range(retries + 1):
        try:
            with request(url, github_api=github_api) as response:
                if response.status != 200:
                    raise SyncError(f"源 JSON 需要 HTTP 200，实际为 {response.status}")
                data = response.read(10_000_001)
                if len(data) > 10_000_000:
                    raise SyncError("单个源 JSON 超过 10 MB 上限")
                return json.loads(data.decode("utf-8-sig"))
        except Exception as error:
            delay = None
            if isinstance(error, HTTPError):
                with error:
                    if github_api and error.code in {403, 429}:
                        delay = github_rate_limit_delay(error, attempt)
            if delay is not None:
                if attempt == retries or delay > MAX_GITHUB_WAIT:
                    raise SyncError(f"GitHub API 限流（HTTP {error.code}），请在 {delay} 秒后重试") from error
                print(f"GitHub API 限流（HTTP {error.code}），{delay} 秒后重试", file=sys.stderr)
            elif attempt == retries or not retryable(error):
                raise
            else:
                delay = 0.5 * 2 ** attempt
            time.sleep(delay)


def get_binary(url, max_bytes=MAX_ARCHIVE_BYTES, retries=2):
    """读取有大小限制的上游归档；此函数不用于表情图片。"""
    for attempt in range(retries + 1):
        try:
            with request(url) as response:
                if response.status != 200:
                    raise SyncError(f"上游归档需要 HTTP 200，实际为 {response.status}")
                length = response.headers.get("Content-Length")
                if length is not None and not length.isdigit():
                    raise SyncError("上游归档的 Content-Length 无效")
                expected = int(length) if length is not None else None
                if expected is not None and expected > max_bytes:
                    raise SyncError(f"上游归档超过 {max_bytes} 字节上限")
                output = io.BytesIO()
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    if output.tell() > max_bytes:
                        raise SyncError(f"上游归档超过 {max_bytes} 字节上限")
                if expected is not None and output.tell() != expected:
                    raise EOFError("上游归档下载不完整")
                return output.getvalue()
        except Exception as error:
            if isinstance(error, HTTPError):
                error.close()
            if attempt == retries or not retryable(error):
                raise
            time.sleep(0.5 * 2 ** attempt)


def source_data(data, label):
    if not isinstance(data, dict) or not re.fullmatch(r"\d+", str(data.get("id", ""))):
        raise SyncError(f"源 JSON 缺少有效的数字包 id：{label}")
    pack_id = str(int(data["id"]))
    entries = data.get("emote")
    entries = [] if entries is None else entries
    if not isinstance(entries, list):
        raise SyncError(f"源 JSON 的 emote 不是数组：{label}")
    if any(not isinstance(item, dict) for item in entries):
        raise SyncError(f"源 JSON 的 emote 含非对象条目：{label}")
    return pack_id, entries


def catalog_records(catalog):
    """每个源文件独立保留；同编号旧版/新版包使用稳定文件名后缀。"""
    files = catalog.get("files")
    if not isinstance(files, list) or not files:
        raise SyncError("上游目录快照不完整：没有任何 JSON 文件")
    counts, seen_files, records = {}, set(), []
    for row in files:
        if not isinstance(row, dict) or not isinstance(row.get("file"), str):
            raise SyncError("上游目录快照含无效文件记录")
        filename = row["file"]
        parts = PurePosixPath(filename).parts
        if (not parts or filename.startswith("/") or "\\" in filename
                or any(part in {".", ".."} for part in parts)
                or not filename.lower().endswith(".json") or filename in seen_files):
            raise SyncError(f"上游目录快照的文件路径无效或重复：{filename}")
        seen_files.add(filename)
        pack_id, _ = source_data(row.get("data"), filename)
        counts[pack_id] = counts.get(pack_id, 0) + 1
        records.append({"id": pack_id, "file": filename, "data": row["data"]})
    seen_keys = set()
    for record in records:
        pack_id = record["id"]
        record["pack_key"] = (pack_id if counts[pack_id] == 1 else
                              f"{pack_id}-{digest_bytes(record['file'].encode())[:8]}")
        if record["pack_key"] in seen_keys:
            raise SyncError("源文件稳定目录编号发生冲突，请检查上游文件名")
        seen_keys.add(record["pack_key"])
    return sorted(records, key=lambda record: (int(record["id"]), record["file"]))


def validate_catalog(config, catalog):
    if not isinstance(catalog, dict) or catalog.get("schema_version") != 1:
        raise SyncError("全集源快照格式不正确")
    for key in ("repository", "ref", "directory"):
        if catalog.get(key) != config["upstream"][key]:
            raise SyncError(f"全集源快照的 {key} 与当前 upstream 配置不一致，请联网同步")
    if not re.fullmatch(r"[0-9a-f]{40}", str(catalog.get("commit", ""))):
        raise SyncError("全集源快照缺少固定上游 commit")
    catalog_records(catalog)


def fetch_upstream_catalog(config):
    """一次解析 commit，加一次不可变 ZIP，完整读取 list，避免 Contents 的千项限制。"""
    upstream = config["upstream"]
    repository, ref, directory = (upstream[key] for key in ("repository", "ref", "directory"))
    api_url = f"https://api.github.com/repos/{repository}/commits/{quote(ref, safe='')}"
    commit_data = get_source(api_url, github_api=True)
    commit = commit_data.get("sha") if isinstance(commit_data, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise SyncError("无法从 GitHub 取得固定上游 commit")
    commit = commit.lower()
    print(f"读取全部上游 JSON：{repository}@{commit[:12]}/{directory}", flush=True)
    archive_bytes = get_binary(f"https://codeload.github.com/{repository}/zip/{commit}")
    files, total, seen = [], 0, set()
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            roots = {PurePosixPath(info.filename).parts[0] for info in archive.infolist()
                     if PurePosixPath(info.filename).parts}
            if len(roots) != 1 or not next(iter(roots)).endswith("-" + commit):
                raise SyncError("上游归档顶级目录与固定 commit 不一致")
            prefix = next(iter(roots)) + "/" + directory + "/"
            for info in archive.infolist():
                if info.is_dir() or not info.filename.startswith(prefix) or not info.filename.lower().endswith(".json"):
                    continue
                filename = info.filename[len(prefix):]
                if filename in seen:
                    raise SyncError(f"归档中存在重复源文件：{filename}")
                seen.add(filename)
                total += info.file_size
                if info.file_size > 10_000_000 or total > MAX_CATALOG_BYTES:
                    raise SyncError("上游 JSON 数据超过允许的解析上限")
                try:
                    data = json.loads(archive.read(info).decode("utf-8-sig"))
                except (UnicodeError, json.JSONDecodeError) as error:
                    raise SyncError(f"上游 JSON 无法解析：{filename}：{error}") from error
                source_data(data, filename)
                files.append({"file": filename, "data": data})
    except zipfile.BadZipFile as error:
        raise SyncError(f"上游归档损坏或不完整：{error}") from error
    catalog = {"schema_version": 1, "repository": repository, "ref": ref,
               "commit": commit, "directory": directory,
               "files": sorted(files, key=lambda row: row["file"])}
    validate_catalog(config, catalog)
    return catalog


def catalog_bytes(catalog):
    compact = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(compact) > MAX_CATALOG_BYTES:
        raise SyncError("全集源快照超过允许大小")
    output = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as stream:
        stream.write(compact)
    return output.getvalue()


def load_upstream_catalog(config, root, previous, offline=False):
    if not offline:
        catalog = fetch_upstream_catalog(config)
        return catalog, catalog_bytes(catalog)
    metadata = previous.get("upstream")
    if not isinstance(metadata, dict) or not metadata.get("catalog_file"):
        raise SyncError("尚无完整上游目录快照；旧版只有选中包，请先联网运行一次同步再使用 --offline")
    blob = inside(root, metadata["catalog_file"]).read_bytes()
    if digest_bytes(blob) != metadata.get("catalog_sha256"):
        raise SyncError("完整上游目录快照 SHA-256 校验失败")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            data = stream.read(MAX_CATALOG_BYTES + 1)
        if len(data) > MAX_CATALOG_BYTES:
            raise SyncError("全集源快照超过允许大小")
        catalog = json.loads(data.decode("utf-8"))
    except (OSError, EOFError, UnicodeError, json.JSONDecodeError) as error:
        raise SyncError(f"完整上游目录快照损坏：{error}") from error
    validate_catalog(config, catalog)
    for key in ("repository", "ref", "commit", "directory"):
        if metadata.get(key) != catalog[key]:
            raise SyncError(f"manifest 与全集快照的 {key} 不一致")
    if metadata.get("pack_count") != len(catalog["files"]):
        raise SyncError("manifest 与全集快照的文件总数不一致")
    return catalog, blob


def upstream_source_url(config, filename, ref=None):
    upstream = config["upstream"]
    path = quote(upstream["directory"] + "/" + filename, safe="/")
    return f"https://raw.githubusercontent.com/{upstream['repository']}/{quote(ref or upstream['ref'], safe='')}/{path}"


def source_location(pack, config, root):
    if pack.get("file"):
        return upstream_source_url(config, pack["file"]), None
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


def unique_group_name(value, pack_id, used_names):
    base = group_name(value)
    name = base
    if name in used_names:
        name = f"{base}（{pack_id}）"
        ordinal = 2
        while name in used_names:
            name = f"{base}（{pack_id}-{ordinal}）"
            ordinal += 1
    used_names.add(name)
    return name


def prepare_packs(config, root, previous, offline, catalog):
    """先编译全集，再筛选下载目标；这里从不请求任何图片。"""
    records = catalog_records(catalog)
    by_file = {record["file"]: record for record in records}
    by_url, by_id = {}, {}
    for record in records:
        by_id.setdefault(record["id"], []).append(record)
        for ref in (config["upstream"]["ref"], catalog["commit"]):
            by_url[upstream_source_url(config, record["file"], ref)] = record
    caches = {pack.get("source"): pack for pack in previous["packs"]}
    selections = {}
    for selection in config["packs"]:
        source, local = source_location(selection, config, root)
        if selection.get("file"):
            record = by_file.get(selection["file"])
            if record is None:
                raise SyncError(f"完整上游目录中不存在指定文件：{selection['file']}")
        elif source in by_url:
            record = by_url[source]
        else:
            if local is not None:
                with local.open(encoding="utf-8-sig") as stream:
                    data = json.load(stream)
            elif offline:
                cached = caches.get(source)
                if not cached:
                    raise SyncError(f"没有选中源 JSON 的快照，不能离线同步：{source}")
                path = inside(root, cached["source_file"])
                if digest_file(path) != cached["source_sha256"]:
                    raise SyncError(f"选中源快照校验失败：{path}")
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            else:
                print(f"读取额外选中源 JSON：{source}", flush=True)
                data = get_source(source)
            pack_id, _ = source_data(data, source)
            existing = by_id.get(pack_id, [])
            identical = [record for record in existing if record["data"] == data]
            if existing:
                if len(identical) != 1:
                    raise SyncError(f"自定义源 ID {pack_id} 与上游目录冲突或无法唯一匹配；请用 file 精确选择上游文件")
                record = identical[0]
            else:
                record = {"id": pack_id, "pack_key": pack_id, "file": None,
                          "data": data, "custom_source": source}
                records.append(record)
                by_id[pack_id] = [record]
        if record["pack_key"] in selections:
            raise SyncError(f"重复选择同一表情包文件：{record['file'] or source}")
        selections[record["pack_key"]] = {"selection": selection, "source": source}

    records.sort(key=lambda record: (int(record["id"]), record["file"] or record.get("custom_source", "")))
    selected, native, snapshots = [], [], {}
    used_names, used_keys = set(), set()
    for record in records:
        data, pack_id, pack_key = record["data"], record["id"], record["pack_key"]
        choice = selections.get(pack_key)
        selection = choice["selection"] if choice else {}
        source = choice["source"] if choice else upstream_source_url(config, record["file"], catalog["commit"])
        _, entries = source_data(data, record["file"] or source)
        name = unique_group_name(selection.get("name") or data.get("text") or f"Bili {pack_id}", pack_id, used_names)
        variant = selection.get("variant", config["variant"])
        pack = {"id": pack_id, "pack_key": pack_key, "file": record["file"],
                "name": name, "source": source, "variant": variant, "items": []}
        if choice:
            pack["source_file"] = f"sources/{pack_key}.json"
            snapshots[pack["source_file"]] = json_bytes(data)
            pack["source_sha256"] = digest_bytes(snapshots[pack["source_file"]])
        for index, entry in enumerate(entries, 1):
            url = choose_url(entry, variant)
            if not url:
                raise SyncError(f"源文件 {record['file'] or source} 第 {index} 个表情没有可用图片链接")
            url = normalize_url(url)
            if "text" in entry and not isinstance(entry["text"], str):
                raise SyncError(f"源文件 {record['file'] or source} 第 {index} 个表情 text 不是字符串")
            text = entry.get("text") or f"表情{index}"
            item = {"key": entry_key(pack_id, text, used_keys), "source_url": url}
            if choice:
                extension = PurePosixPath(urlsplit(url).path).suffix.lower()
                if extension not in IMAGE_EXTS:
                    raise SyncError(f"选中图片暂不支持无扩展名或此图片格式：{url}")
                item["path"] = f"images/{pack_id}/{digest_bytes(url.encode())[:24]}{extension}"
            pack["items"].append(item)
        native.append(pack)
        if choice:
            selected.append(pack)
    return selected, native, snapshots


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


def make_documents(config, packs, native_packs=None):
    native_packs = packs if native_packs is None else native_packs
    documents = {filename: [] for filename in OUTPUTS}
    for pack in native_packs:
        relative = f"packs/{pack['pack_key']}/bilibili.json"
        group = {"name": pack["name"], "type": "image", "items": [
            {"key": item["key"], "val": item["source_url"]} for item in pack["items"]]}
        documents[relative] = [group] if pack["items"] else []
        if pack["items"]:
            # 只加速加载 JSON；其图片 URL 始终直接使用上游所给地址。
            documents["artalk.bilibili.json"].append(hosted_urls(config, relative)[1])
    for pack in packs:
        groups = [{"name": pack["name"], "type": "image", "items": []} for _ in range(2)]
        for item in pack["items"]:
            for group, url in zip(groups, hosted_urls(config, item["path"])):
                group["items"].append({"key": item["key"], "val": url})
        for index, (filename, group) in enumerate(zip(PACK_OUTPUTS[:2], groups)):
            relative = f"packs/{pack['pack_key']}/{filename}"
            documents[relative] = [group] if pack["items"] else []
            if pack["items"]:
                documents[OUTPUTS[index]].append(hosted_urls(config, relative)[index])
    return documents


def native_inventory(packs):
    return [{"id": pack["id"], "pack_key": pack["pack_key"], "file": pack["file"],
             "name": pack["name"], "count": len(pack["items"])} for pack in packs]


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
    catalog, compressed_catalog = load_upstream_catalog(config, root, previous, offline)
    packs, native_packs, snapshots = prepare_packs(config, root, previous, offline, catalog)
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
                "cdn_template": config["cdn_template"],
                "upstream": {**{key: catalog[key] for key in ("repository", "ref", "commit", "directory")},
                             "catalog_file": CATALOG_FILE,
                             "catalog_sha256": digest_bytes(compressed_catalog),
                             "pack_count": len(catalog["files"])},
                "native_packs": native_inventory(native_packs),
                "native_pack_keys": [pack["pack_key"] for pack in native_packs],
                "native_empty_pack_keys": [pack["pack_key"] for pack in native_packs if not pack["items"]],
                "native_total_entries": sum(len(pack["items"]) for pack in native_packs),
                "packs": packs,
                "total_images": len(assets), "total_bytes": sum(value["size_bytes"] for value in stats.values())}
    documents = make_documents(config, packs, native_packs)
    payloads = dict(snapshots)
    payloads[CATALOG_FILE] = compressed_catalog
    payloads.update({name: json_bytes(data) for name, data in documents.items()})
    payloads["manifest.json"] = json_bytes(manifest)
    publish(root, payloads)
    check(config, root)
    total = manifest["total_bytes"]
    print(f"完成：{len(native_packs)} 个原生清单（{len(manifest['native_empty_pack_keys'])} 个空包）；"
          f"下载选择 {len(packs)} 个包，{len(assets)} 个图片文件，{total:,} 字节（{total / 2**20:.2f} MiB）。")
    all_images = sum(path.stat().st_size for path in (root / "images").rglob("*") if path.is_file() and not path.name.endswith(".part"))
    if all_images > 150_000_000:
        print("提示：保留的图片累计超过 150 MB；jsDelivr 默认包体积限制可能影响加速，请改用合适的 CDN 或拆分仓库。", file=sys.stderr)
    return manifest


def check(config, root):
    manifest = previous_manifest(root)
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("layout_version") != LAYOUT_VERSION:
        raise SyncError("manifest.json 尚未使用全量原生清单布局；旧版请先联网同步一次取得完整目录快照")
    if manifest.get("config_sha256") != config_fingerprint(config):
        raise SyncError("当前配置与生成清单时不同；请重新同步（已有全集快照可使用 --offline）")
    for key in ("repository", "ref", "cdn_template"):
        if manifest.get(key) != config[key]:
            raise SyncError(f"manifest.json 的 {key} 与当前配置不同，请重新生成清单")
    catalog, _ = load_upstream_catalog(config, root, manifest, offline=True)
    expected_packs, native_packs, _ = prepare_packs(config, root, manifest, True, catalog)
    if manifest.get("native_packs") != native_inventory(native_packs):
        raise SyncError("manifest 的全集原生包目录与源快照不一致")
    if manifest.get("native_pack_keys") != [pack["pack_key"] for pack in native_packs]:
        raise SyncError("manifest 的全集原生包编号不完整或顺序不同")
    if manifest.get("native_empty_pack_keys") != [pack["pack_key"] for pack in native_packs if not pack["items"]]:
        raise SyncError("manifest 的原生空包记录不一致")
    if manifest.get("native_total_entries") != sum(len(pack["items"]) for pack in native_packs):
        raise SyncError("manifest 的全集原生表情总数不一致")
    seen_groups, seen_keys = set(), set()
    for pack in native_packs:
        if pack["name"] != group_name(pack["name"]) or pack["name"] in seen_groups:
            raise SyncError("原生分组名称不安全或重复")
        seen_groups.add(pack["name"])
        for item in pack["items"]:
            key = item["key"]
            if not isinstance(key, str) or not key or any(not (c.isalnum() or c in "_-") for c in key) or key in seen_keys:
                raise SyncError(f"表情 key 不安全或重复：{key}")
            seen_keys.add(key)
    if len(manifest["packs"]) != len(expected_packs):
        raise SyncError("manifest 中选中下载的包数量与配置不一致")
    assets = {}
    for pack, expected in zip(manifest["packs"], expected_packs):
        for field, value in expected.items():
            if field != "items" and pack.get(field) != value:
                raise SyncError(f"选中包 {expected['pack_key']} 的 {field} 与源快照不一致")
        source_path = inside(root, pack["source_file"])
        if digest_file(source_path) != pack["source_sha256"]:
            raise SyncError(f"选中源 JSON 校验失败：{pack['source_file']}")
        if len(pack["items"]) != len(expected["items"]):
            raise SyncError(f"选中包 {pack['pack_key']} 的表情数量不一致")
        for item, expected_item in zip(pack["items"], expected["items"]):
            if any(item.get(field) != value for field, value in expected_item.items()):
                raise SyncError(f"选中包 {pack['pack_key']} 的 key、原生链接或本地路径与源快照不一致")
            target = inside(root, item["path"])
            if item["path"] not in assets:
                if not cached_asset(target, item):
                    raise SyncError(f"图片缺失、大小或 SHA-256 不匹配：{item['path']}")
                assets[item["path"]] = item
            elif any(assets[item["path"]][field] != item[field] for field in ("size_bytes", "sha256", "source_url")):
                raise SyncError(f"同一图片的记录不一致：{item['path']}")
    if manifest["total_images"] != len(assets) or manifest["total_bytes"] != sum(item["size_bytes"] for item in assets.values()):
        raise SyncError("manifest.json 的已下载图片总数量或体积不一致")
    for filename, expected in make_documents(config, expected_packs, native_packs).items():
        with (root / filename).open(encoding="utf-8") as stream:
            if json.load(stream) != expected:
                raise SyncError(f"{filename} 与对应源快照、分组或链接不一致")
    print("校验通过：全部原生清单、所选仓库清单、根索引、完整源快照及所选图片一致。", flush=True)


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
