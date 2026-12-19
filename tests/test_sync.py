"""离线可运行的 HTTP 集成测试；不会访问 GitHub 或 Bilibili。"""

import base64
import copy
from collections import Counter
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync.py"
SPEC = importlib.util.spec_from_file_location("emoticons_sync", SCRIPT)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1kAAAAASUVORK5CYII=")
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
WEBP = b"RIFF\x16\x00\x00\x00WEBPVP8L\x09\x00\x00\x00\x2f\x00\x00\x00\x00\x07\xd0\xff\xfe\xf7\xbf\xff\x81\x88\xe8\x7f\x00"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server.state
        state["calls"][self.path] += 1
        if self.path == "/head.json":
            payload, mime, status = sync.json_bytes({
                "sha": hashlib.sha1(sync.json_bytes(state["catalog"])).hexdigest()
            }), "application/json", 200
        elif self.path == "/archive.zip":
            archive = io.BytesIO()
            commit = hashlib.sha1(sync.json_bytes(state["catalog"])).hexdigest()
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"BiliEmoji-cron-{commit}/README.md", "fixture repository")
                for name, data in state["catalog"].items():
                    z.writestr(f"BiliEmoji-cron-{commit}/list/{name}", sync.json_bytes(data))
            payload, mime, status = archive.getvalue(), "application/zip", 200
        elif self.path == "/pack.json":
            payload, mime, status = sync.json_bytes(state["pack"]), "application/json", 200
        elif self.path == "/partial.png":
            payload, mime, status = PNG[:20], "image/png", 206
        elif self.path == "/truncated.png":
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG) + 10))
            self.end_headers()
            self.wfile.write(PNG)
            self.close_connection = True
            return
        elif self.path in state["files"]:
            payload, mime = state["files"][self.path]
            status = 200
        else:
            payload, mime, status = b"missing", "text/plain", 404
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="emoticons-test-")
        self.root = Path(self.temporary.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.server.state = {"calls": Counter(), "files": {
            "/a.png": (PNG, "image/png"),
            "/a.gif": (GIF, "image/gif"),
            "/a.webp": (WEBP, "image/webp"),
        }, "pack": {
            "id": 7, "text": "猫[测试](+)",
            "emote": [
                {"text": '微笑"[]<&', "url": self.base + "/a.png",
                 "gif_url": self.base + "/a.gif", "webp_url": self.base + "/a.webp"},
                {"text": "同名表情", "url": self.base + "/a.png"},
                {"text": "同名表情", "url": self.base + "/a.png"},
            ],
        }}
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.server.state["catalog"] = {
            "7-test.json": self.server.state["pack"],
            "9-native-only.json": {
                "id": 9, "text": "仅原生包", "emote": [
                    {"text": "仅原生表情", "url": self.base + "/must-not-fetch.png"},
                ],
            },
        }
        self.external_calls = []
        self.original_request = sync.request
        self.request_patch = patch.object(sync, "request", side_effect=self.route_request)
        self.request_patch.start()
        self.config_path = self.root / "config.json"
        self.config_path.write_bytes(sync.json_bytes({
            "repository": "owner/emoticons", "ref": "main", "variant": "auto",
            "cdn_template": "https://cdn.jsdelivr.net/gh/{repository}@{ref}/{path}",
            "packs": [{"file": "7-test.json"}],
        }))
        self.config = sync.load_config(self.config_path)

    def tearDown(self):
        self.request_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def route_request(self, url, timeout=30, *, github_api=False):
        self.external_calls.append(url)
        if url.startswith("https://api.github.com/repos/lrhtony/BiliEmoji-cron/commits/"):
            self.assertTrue(github_api)
            return self.original_request(self.base + "/head.json", timeout)
        self.assertFalse(github_api)
        if url.startswith("https://codeload.github.com/lrhtony/BiliEmoji-cron/zip/"):
            return self.original_request(self.base + "/archive.zip", timeout)
        if url.startswith(self.base + "/"):
            return self.original_request(url, timeout)
        raise AssertionError(f"测试不允许外部网络：{url}")

    def run_sync(self, offline=False):
        return sync.sync(self.config, self.root, workers=2, offline=offline)

    def read(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def test_three_outputs_have_identical_safe_keys_and_absolute_image_urls(self):
        manifest = self.run_sync()
        documents = [self.read(f"packs/7/{filename}") for filename in sync.PACK_OUTPUTS]
        self.assertTrue(all(isinstance(document, list) and len(document) == 1 for document in documents))
        signatures = [[(group["name"], group["type"], [item["key"] for item in group["items"]])
                       for group in document] for document in documents]
        self.assertEqual(signatures[0], signatures[1])
        self.assertEqual(signatures[0], signatures[2])
        self.assertEqual(documents[0][0]["name"], "猫［测试］（＋）")
        keys = signatures[0][0][2]
        self.assertEqual(keys, ["微笑_", "同名表情", "同名表情_7"])
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(all(c.isalnum() or c in "_-" for c in key) for key in keys))
        self.assertTrue(documents[0][0]["items"][0]["val"].startswith("https://raw.githubusercontent.com/owner/emoticons/main/images/7/"))
        self.assertTrue(documents[1][0]["items"][0]["val"].startswith("https://cdn.jsdelivr.net/gh/owner/emoticons@main/images/7/"))
        self.assertEqual(documents[2][0]["items"][0]["val"], self.base + "/a.gif")
        self.assertEqual(manifest["total_images"], 2)
        self.assertEqual(manifest["total_bytes"], len(PNG) + len(GIF))
        self.assertEqual(manifest["schema_version"], 3)
        self.assertEqual(manifest["layout_version"], 3)
        self.assertEqual(self.read("artalk.github.json"), [
            "https://raw.githubusercontent.com/owner/emoticons/main/packs/7/github.json"])
        self.assertEqual(self.read("artalk.cdn.json"), [
            "https://cdn.jsdelivr.net/gh/owner/emoticons@main/packs/7/cdn.json"])
        self.assertEqual(self.read("artalk.bilibili.json"), [
            "https://cdn.jsdelivr.net/gh/owner/emoticons@main/packs/7/bilibili.json",
            "https://cdn.jsdelivr.net/gh/owner/emoticons@main/packs/9/bilibili.json"])
        native = self.read("packs/9/bilibili.json")
        self.assertEqual(native[0]["items"][0]["val"], self.base + "/must-not-fetch.png")
        self.assertFalse((self.root / "packs/9/github.json").exists())
        self.assertFalse((self.root / "packs/9/cdn.json").exists())
        self.assertFalse((self.root / "images/9").exists())
        self.assertEqual(self.server.state["calls"]["/must-not-fetch.png"], 0)
        sync.check(self.config, self.root)

    def test_variant_changes_preserve_keys_and_webp_falls_back_to_gif(self):
        self.run_sync()
        keys = [item["key"] for item in self.read("packs/7/bilibili.json")[0]["items"]]
        for variant, extension in (("url", ".png"), ("webp", ".webp")):
            self.config["variant"] = variant
            self.run_sync()
            items = self.read("packs/7/bilibili.json")[0]["items"]
            self.assertEqual(keys, [item["key"] for item in items])
            self.assertTrue(items[0]["val"].endswith(extension))
        del self.server.state["pack"]["emote"][0]["webp_url"]
        self.run_sync()
        self.assertEqual(self.read("packs/7/bilibili.json")[0]["items"][0]["val"], self.base + "/a.gif")

    def test_cache_reuse_and_corrupted_file_repair(self):
        first = self.run_sync()
        requests_before = self.server.state["calls"]["/a.gif"]
        self.run_sync()
        self.assertEqual(self.server.state["calls"]["/a.gif"], requests_before)
        image = self.root / first["packs"][0]["items"][0]["path"]
        corrupted = bytearray(image.read_bytes())
        corrupted[-1] ^= 1
        image.write_bytes(corrupted)
        with self.assertRaises(sync.SyncError):
            sync.check(self.config, self.root)
        self.run_sync()
        self.assertEqual(image.read_bytes(), GIF)
        self.assertEqual(self.server.state["calls"]["/a.gif"], requests_before + 1)

    def test_offline_rebuild_and_custom_proxy_template_make_no_requests(self):
        self.run_sync()
        self.config["repository"] = "another/emoticons"
        self.config["cdn_template"] = "https://proxy.example/{raw_url}"
        with patch.object(sync, "request", side_effect=AssertionError("离线模式不允许网络")):
            self.run_sync(offline=True)
            sync.check(self.config, self.root)
        image = self.read("packs/7/cdn.json")[0]["items"][0]["val"]
        self.assertTrue(image.startswith("https://proxy.example/https://raw.githubusercontent.com/another/emoticons/main/"))
        self.assertEqual(self.read("artalk.bilibili.json"), [
            "https://proxy.example/https://raw.githubusercontent.com/another/emoticons/main/packs/7/bilibili.json",
            "https://proxy.example/https://raw.githubusercontent.com/another/emoticons/main/packs/9/bilibili.json"])

    def test_failed_download_preserves_all_previous_published_json(self):
        self.run_sync()
        names = [str(path.relative_to(self.root)) for path in self.root.rglob("*")
                 if path.is_file() and path.name != "config.json" and "images" not in path.parts]
        previous = {name: (self.root / name).read_bytes() for name in names}
        self.server.state["pack"]["emote"].append({"text": "丢失图片", "url": self.base + "/missing.png"})
        with self.assertRaisesRegex(sync.SyncError, "不发布新清单"):
            self.run_sync()
        for name in names:
            self.assertEqual((self.root / name).read_bytes(), previous[name])
        self.assertEqual(list(self.root.rglob("*.part")), [])

    def test_partial_response_is_rejected_and_truncation_retried(self):
        for name, attempts in (("partial", 1), ("truncated", 3)):
            item = {"source_url": self.base + f"/{name}.png", "path": f"images/7/{name}.png"}
            with patch.object(sync.time, "sleep"), self.assertRaises(Exception):
                sync.download_asset(item, self.root, None, 20_000_000, False)
            self.assertEqual(self.server.state["calls"][f"/{name}.png"], attempts)
            self.assertFalse((self.root / item["path"]).exists())
            self.assertEqual(list(self.root.rglob("*.part")), [])

    def test_local_json_and_empty_pack(self):
        local = self.root / "本地源.json"
        local.write_bytes(b"\xef\xbb\xbf" + sync.json_bytes({"id": 99, "text": "空包"}))
        self.config["packs"] = [{"source": "本地源.json"}]
        manifest = self.run_sync()
        self.assertEqual(manifest["total_images"], 0)
        self.assertEqual(self.read("artalk.github.json"), [])
        self.assertEqual(self.read("packs/99/bilibili.json"), [])
        self.assertEqual(len(self.read("artalk.bilibili.json")), 2)
        self.assertTrue((self.root / manifest["packs"][0]["source_file"]).is_file())
        self.assertFalse((self.root / "images").exists())

    def test_empty_selection_converts_every_source_without_image_requests(self):
        raw = json.loads(self.config_path.read_text())
        raw["packs"] = []
        self.config_path.write_bytes(sync.json_bytes(raw))
        self.config = sync.load_config(self.config_path)
        self.server.state["catalog"]["99-empty.json"] = {"id": 99, "text": "没有表情"}
        # Native links need no local filename or image extension.
        self.server.state["catalog"]["9-native-only.json"]["emote"][0]["url"] = self.base + "/native-resource"
        manifest = self.run_sync()
        self.assertEqual(manifest["total_images"], 0)
        self.assertEqual(manifest["total_bytes"], 0)
        self.assertEqual(manifest["packs"], [])
        self.assertEqual(manifest["upstream"]["pack_count"], 3)
        self.assertEqual(self.read("artalk.github.json"), [])
        self.assertEqual(self.read("artalk.cdn.json"), [])
        self.assertEqual(len(self.read("artalk.bilibili.json")), 2)
        self.assertEqual(self.read("packs/99/bilibili.json"), [])
        self.assertEqual(self.read("packs/9/bilibili.json")[0]["items"][0]["val"], self.base + "/native-resource")
        self.assertFalse((self.root / "images").exists())
        self.assertEqual(set(self.server.state["calls"]), {"/head.json", "/archive.zip"})
        with patch.object(sync, "request", side_effect=AssertionError("离线模式不允许网络")):
            self.run_sync(offline=True)
            sync.check(self.config, self.root)

    def test_duplicate_upstream_ids_keep_both_files_and_selected_variants_match(self):
        other = copy.deepcopy(self.server.state["pack"])
        other["emote"] = [{"text": "同名表情", "url": self.base + "/duplicate-must-not-fetch.gif"}]
        self.server.state["catalog"]["7-renamed.json"] = other
        manifest = self.run_sync()
        selected_key = manifest["packs"][0]["pack_key"]
        self.assertRegex(selected_key, r"^7-[0-9a-f]{8}$")
        native_paths = sorted(self.root.glob("packs/7-*/bilibili.json"))
        self.assertEqual(len(native_paths), 2)
        self.assertEqual(len(self.read("artalk.bilibili.json")), 3)
        selected = [self.read(f"packs/{selected_key}/{name}")[0] for name in sync.PACK_OUTPUTS]
        self.assertEqual(selected[0]["name"], selected[2]["name"])
        self.assertEqual([i["key"] for i in selected[0]["items"]], [i["key"] for i in selected[2]["items"]])
        all_groups = [json.loads(path.read_text())[0] for path in self.root.glob("packs/*/bilibili.json")]
        keys = [item["key"] for group in all_groups for item in group["items"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(all_groups), len({group["name"] for group in all_groups}))
        self.assertEqual(self.server.state["calls"]["/duplicate-must-not-fetch.gif"], 0)
        other_key = next(path.parent.name for path in native_paths if path.parent.name != selected_key)
        self.assertFalse((self.root / f"packs/{other_key}/github.json").exists())
        self.assertFalse((self.root / f"packs/{other_key}/cdn.json").exists())
        with patch.object(sync, "request", side_effect=AssertionError("离线模式不允许网络")):
            self.run_sync(offline=True)
            sync.check(self.config, self.root)

    def test_invalid_unselected_json_preserves_published_outputs(self):
        self.run_sync()
        previous = {str(path.relative_to(self.root)): path.read_bytes()
                    for path in self.root.rglob("*") if path.is_file()}
        self.server.state["catalog"]["9-native-only.json"]["emote"] = "invalid array"
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        for name, content in previous.items():
            self.assertEqual((self.root / name).read_bytes(), content, name)

    def test_native_document_and_full_catalog_corruption_are_detected(self):
        manifest = self.run_sync()
        path = self.root / "packs/9/bilibili.json"
        original = path.read_bytes()
        data = json.loads(original)
        data[0]["items"][0]["val"] = "https://invalid.example/other.png"
        path.write_bytes(sync.json_bytes(data))
        with self.assertRaises(sync.SyncError):
            sync.check(self.config, self.root)
        path.write_bytes(original)
        snapshot = self.root / manifest["upstream"]["catalog_file"]
        corrupted = bytearray(snapshot.read_bytes())
        corrupted[-1] ^= 1
        snapshot.write_bytes(corrupted)
        with self.assertRaises(sync.SyncError):
            sync.check(self.config, self.root)
        with patch.object(sync, "request", side_effect=AssertionError("不应悄悄联网修复")):
            with self.assertRaises(sync.SyncError):
                self.run_sync(offline=True)

    def test_check_detects_wrong_url_and_config_is_validated_before_download(self):
        self.run_sync()
        filename = "packs/7/cdn.json"
        original = (self.root / filename).read_bytes()
        data = self.read(filename)
        data[0]["items"][0]["val"] = "https://invalid.example/wrong.png"
        (self.root / filename).write_bytes(sync.json_bytes(data))
        with self.assertRaisesRegex(sync.SyncError, "packs/7/cdn.json"):
            sync.check(self.config, self.root)
        (self.root / filename).write_bytes(original)
        (self.root / "artalk.cdn.json").write_bytes(sync.json_bytes(["https://invalid.example/wrong.json"]))
        with self.assertRaisesRegex(sync.SyncError, "artalk.cdn.json"):
            sync.check(self.config, self.root)
        raw = json.loads(self.config_path.read_text())
        raw["cdn_template"] = "https://cdn.example/{unknown}"
        self.config_path.write_bytes(sync.json_bytes(raw))
        with self.assertRaisesRegex(sync.SyncError, "cdn_template"):
            sync.load_config(self.config_path)

    def test_changed_pack_selection_or_variant_is_detected_until_regeneration(self):
        self.run_sync()
        self.config["packs"][0]["name"] = "改名后的分组"
        with self.assertRaisesRegex(sync.SyncError, "当前配置"):
            sync.check(self.config, self.root)
        self.run_sync(offline=True)
        self.assertEqual(self.read("packs/7/github.json")[0]["name"], "改名后的分组")
        self.config["variant"] = "url"
        with self.assertRaisesRegex(sync.SyncError, "当前配置"):
            sync.check(self.config, self.root)
        self.run_sync(offline=True)
        self.assertTrue(self.read("packs/7/bilibili.json")[0]["items"][0]["val"].endswith(".png"))

    def test_short_key_conflicts_and_deselected_pack_files_are_preserved(self):
        long_name = "很长的安全名称" * 20
        local = self.root / "second.json"
        local.write_bytes(sync.json_bytes({"id": 8, "text": "第二包", "emote": [
            {"text": "同名表情", "url": self.base + "/a.png"},
            {"text": "同名表情", "url": self.base + "/a.png"},
            {"text": "tv_点赞", "url": self.base + "/a.png"},
            {"text": "doge_金箍", "url": self.base + "/a.png"},
            {"text": long_name, "url": self.base + "/a.png"},
        ]}))
        self.config["packs"].append({"source": "second.json"})
        manifest = self.run_sync()
        items = self.read("packs/8/github.json")[0]["items"]
        self.assertEqual([item["key"] for item in items], [
            "同名表情_8", "同名表情_8_2", "tv_点赞", "doge_金箍", long_name])
        previous = {filename: (self.root / f"packs/8/{filename}").read_bytes()
                    for filename in sync.PACK_OUTPUTS}
        old_image = self.root / manifest["packs"][1]["items"][0]["path"]
        self.config["packs"] = self.config["packs"][:1]
        with patch.object(sync, "request", side_effect=AssertionError("离线模式不允许网络")):
            self.run_sync(offline=True)
        for filename in sync.PACK_OUTPUTS:
            self.assertEqual((self.root / f"packs/8/{filename}").read_bytes(), previous[filename])
        self.assertTrue(old_image.exists())
        self.assertEqual(len(self.read("artalk.github.json")), 1)
        self.assertTrue(self.read("artalk.github.json")[0].endswith("/packs/7/github.json"))

    def test_old_selected_only_cache_requires_first_online_full_catalog_sync(self):
        self.run_sync()
        manifest = self.read("manifest.json")
        manifest["schema_version"] = 2
        manifest["layout_version"] = 2
        catalog_path = self.root / manifest["upstream"]["catalog_file"]
        catalog_path.unlink()
        del manifest["upstream"]
        manifest.pop("native_pack_keys", None)
        manifest.pop("native_empty_pack_keys", None)
        manifest.pop("native_total_entries", None)
        for index, item in enumerate(manifest["packs"][0]["items"]):
            item["key"] = f"bili_7_old_key_{index}"
        (self.root / "manifest.json").write_bytes(sync.json_bytes(manifest))
        for filename in sync.OUTPUTS:
            (self.root / filename).write_bytes(sync.json_bytes([{
                "name": "旧版嵌入组", "type": "image", "items": []}]))
        shutil.rmtree(self.root / "packs")
        with self.assertRaises(sync.SyncError):
            sync.check(self.config, self.root)
        with patch.object(sync, "request", side_effect=AssertionError("迁移不应访问网络")):
            with self.assertRaises(sync.SyncError):
                self.run_sync(offline=True)
        image_calls = sum(self.server.state["calls"][name] for name in ("/a.png", "/a.gif"))
        new_manifest = self.run_sync()
        self.assertEqual(new_manifest["schema_version"], 3)
        self.assertEqual(new_manifest["layout_version"], 3)
        self.assertEqual(image_calls, sum(self.server.state["calls"][name] for name in ("/a.png", "/a.gif")))
        self.assertEqual(self.read("packs/7/github.json")[0]["items"][0]["key"], "微笑_")
        self.assertTrue(all(isinstance(url, str) for url in self.read("artalk.github.json")))


if __name__ == "__main__":
    unittest.main()
