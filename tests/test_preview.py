"""Preview state is persistent; cache is only an optional accelerator."""
from contextlib import redirect_stdout
from copy import deepcopy
import gzip
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from scripts import preview, sync


def png(color, size=(12, 12)):
    buffer = io.BytesIO()
    Image.new("RGBA", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def fake_response(data=b"abc", status=200, length=None, error=None):
    result = Mock()
    result.status = status
    result.headers = {"Content-Length": str(len(data) if length is None else length)}
    result.__enter__ = Mock(return_value=result)
    result.__exit__ = Mock(return_value=False)
    stream = io.BytesIO(data)
    result.read.side_effect = error or stream.read
    return result


class PreviewFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "persistent"
        self.cache = self.root / "cache"
        self.site = self.root / "site"
        self.output = self.root / "_site"
        self.plan_path = self.root / "plan.json"
        self.site.mkdir()
        (self.site / "index.html").write_text("<!doctype html><title>Emoji</title>", encoding="utf-8")
        self.config = {
            "repository": "example/emoticons", "ref": "main",
            "upstream": {"repository": "lrhtony/BiliEmoji-cron", "ref": "master", "directory": "list"},
            "packs": [],
        }
        self.url = lambda name: "https://i0.hdslb.com/bfs/emote/" + name + ".png"
        self.image_bytes = {
            self.url("red"): png((255, 0, 0, 255)),
            self.url("blue"): png((0, 0, 255, 255)),
            self.url("green"): png((0, 255, 0, 255)),
            self.url("yellow"): png((255, 255, 0, 255)),
        }
        self.catalog = {
            "schema_version": 1, "repository": "lrhtony/BiliEmoji-cron",
            "ref": "master", "directory": "list", "commit": "a" * 40,
            "files": [
                {"file": "1-甲.json", "data": {"id": 1, "text": "甲", "emote": [
                    {"text": "红", "url": self.url("red"), "gif_url": self.url("unused")},
                    {"text": "蓝", "url": self.url("blue")},
                ]}},
                {"file": "2-乙.json", "data": {"id": 2, "text": "乙", "emote": [
                    {"text": "绿", "url": self.url("green")},
                ]}},
                {"file": "3-空.json", "data": {"id": 3, "text": "空", "emote": []}},
            ],
        }
        self.selected = []
        self.requests = []
        self.round = 0
        self.write_snapshot()

    def write_snapshot(self, pretty=False):
        (self.root / "config.json").write_text(json.dumps(self.config, ensure_ascii=False), encoding="utf-8")
        config = sync.load_config(self.root / "config.json")
        (self.root / "sources").mkdir(exist_ok=True)
        blob = (gzip.compress(json.dumps(self.catalog, indent=4, ensure_ascii=False).encode(), mtime=1234)
                if pretty else sync.catalog_bytes(self.catalog))
        (self.root / "sources/upstream.json.gz").write_bytes(blob)
        records = sync.catalog_records(self.catalog)
        manifest = {
            "schema_version": 3,
            "config_sha256": sync.config_fingerprint(config),
            "upstream": {key: self.catalog[key] for key in ("repository", "ref", "directory", "commit")},
            "packs": self.selected,
            "native_packs": [{"id": row["id"], "pack_key": row["pack_key"],
                              "name": row["data"]["text"], "file": row["file"],
                              "count": len(row["data"].get("emote") or [])} for row in records],
        }
        manifest["upstream"].update({
            "catalog_file": "sources/upstream.json.gz",
            "catalog_sha256": preview.sha256(blob), "pack_count": len(records),
        })
        (self.root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    def download(self, url, **kwargs):
        self.requests.append(url)
        if url not in self.image_bytes:
            raise preview.PreviewError("missing fixture image")
        return self.image_bytes[url]

    def plan(self, **kwargs):
        return preview.build_plan(self.root, self.state, self.plan_path, shards=4, **kwargs)

    def run_plan(self, plan):
        self.round += 1
        results = self.root / ("results-" + str(self.round))
        with patch.object(preview, "download_bytes", side_effect=self.download), redirect_stdout(io.StringIO()):
            for row in plan["matrix"]["include"]:
                preview.render_shard(self.root, self.plan_path, row["shard"], self.cache,
                                     results / ("shard-" + str(row["shard"])), workers=2)
        summary = preview.assemble(self.root, self.plan_path, self.state, results, self.site, self.output)
        return summary, results

    def initial(self):
        plan = self.plan()
        summary, results = self.run_plan(plan)
        self.assertEqual(summary["ready_packs"], 2)
        self.assertEqual(summary["failed_packs"], 0)
        return summary, results

    def test_first_build_uses_static_urls_and_publishes_only_nonempty_packs(self):
        summary, _ = self.initial()
        self.assertEqual(set(self.requests), {self.url("red"), self.url("blue"), self.url("green")})
        self.assertEqual(summary["total_packs"], 2)
        self.assertEqual(summary["empty_packs"], 1)
        catalog = preview.read_json(self.output / "catalog.json")
        self.assertEqual([row["pack_key"] for row in catalog["packs"]], ["1", "2"])
        self.assertTrue(all("?v=" in row["preview"] for row in catalog["packs"]))
        self.assertTrue((self.output / ".nojekyll").exists())
        self.assertFalse((self.output / "state.json").exists())
        self.assertFalse((self.output / "cache").exists())

    def test_unchanged_run_does_not_download_render_or_rewrite_previews(self):
        self.initial()
        paths = [self.state / "state.json", self.state / "catalog.json",
                 self.state / "previews/1.webp", self.state / "previews/2.webp"]
        mtimes = {path: path.stat().st_mtime_ns for path in paths}
        self.requests.clear()
        plan = self.plan()
        self.assertEqual(plan["changed_count"], 0)
        self.assertFalse(plan["needs_publish"])
        with patch.object(preview, "contact_sheet", side_effect=AssertionError("Unexpected rendering")):
            summary, _ = self.run_plan(plan)
        self.assertEqual(self.requests, [])
        self.assertEqual(summary["changed_files"], 0)
        self.assertEqual(mtimes, {path: path.stat().st_mtime_ns for path in paths})

    def test_one_changed_json_only_redraws_one_pack_and_downloads_one_new_url(self):
        self.initial()
        second = self.state / "previews/2.webp"
        old_second = (second.read_bytes(), second.stat().st_mtime_ns)
        old_first = preview.file_hash(self.state / "previews/1.webp")
        self.catalog["files"][0]["data"]["emote"][0]["url"] = self.url("yellow")
        self.write_snapshot()
        self.requests.clear()
        plan = self.plan()
        self.assertEqual([row["pack_key"] for row in plan["packs"] if row["changed"]], ["1"])
        summary, _ = self.run_plan(plan)
        self.assertEqual(summary["rendered_packs"], 1)
        self.assertEqual(self.requests, [self.url("yellow")])
        self.assertEqual(old_second, (second.read_bytes(), second.stat().st_mtime_ns))
        self.assertNotEqual(old_first, preview.file_hash(self.state / "previews/1.webp"))

    def test_losing_all_thumbnail_cache_does_not_invalidate_completed_packs(self):
        self.initial()
        shutil.rmtree(self.cache)
        self.requests.clear()
        plan = self.plan()
        self.assertEqual(plan["matrix"]["include"], [])
        self.run_plan(plan)
        self.assertEqual(self.requests, [])
        self.assertFalse(self.cache.exists())

    def test_formatting_key_order_archive_bytes_and_upstream_commit_do_not_invalidate(self):
        self.initial()
        self.catalog["commit"] = "b" * 40
        for row in self.catalog["files"]:
            row["data"] = dict(reversed(list(row["data"].items())))
        self.write_snapshot(pretty=True)
        plan = self.plan()
        self.assertEqual(plan["changed_count"], 0)
        self.assertFalse(plan["needs_publish"])

    def test_failed_changed_pack_retains_its_old_image_and_successful_source_hash(self):
        self.initial()
        before = preview.load_state(self.state)["packs"]["1"]
        before_image = (self.state / "previews/1.webp").read_bytes()
        self.catalog["files"][0]["data"]["emote"][0]["url"] = self.url("broken")
        self.write_snapshot()
        summary, _ = self.run_plan(self.plan())
        after = preview.load_state(self.state)["packs"]["1"]
        self.assertEqual(after, before)
        self.assertEqual((self.state / "previews/1.webp").read_bytes(), before_image)
        self.assertEqual(summary["stale_packs"], 1)
        self.assertEqual(summary["failed_packs"], 1)
        self.assertEqual(preview.read_json(self.output / "catalog.json")["packs"][0]["status"], "stale")
        self.assertEqual(self.plan()["changed_count"], 1)

    def test_failed_new_pack_is_pending_not_a_success_placeholder(self):
        self.catalog["files"][0]["data"]["emote"][0]["url"] = self.url("broken")
        self.write_snapshot()
        summary, _ = self.run_plan(self.plan())
        self.assertEqual(summary["ready_packs"], 1)
        self.assertEqual(summary["pending_packs"], 1)
        self.assertNotIn("1", preview.load_state(self.state)["packs"])
        item = preview.read_json(self.output / "catalog.json")["packs"][0]
        self.assertIsNone(item["preview"])
        self.assertEqual(item["status"], "pending")

    def test_failed_forced_redraw_keeps_an_already_current_verified_preview_ready(self):
        self.initial()
        plan = self.plan(force=True)
        with patch.object(preview, "contact_sheet", side_effect=preview.PreviewError("temporary renderer failure")):
            summary, _ = self.run_plan(plan)
        self.assertEqual(summary["failed_packs"], 2)
        self.assertEqual(summary["ready_packs"], 2)
        self.assertEqual(summary["stale_packs"], 0)
        self.assertEqual(self.plan()["changed_count"], 0)

    def test_missing_preview_rebuilds_only_that_pack_using_cached_thumbnails(self):
        self.initial()
        (self.state / "previews/1.webp").unlink()
        self.requests.clear()
        plan = self.plan()
        self.assertEqual([row["pack_key"] for row in plan["packs"] if row["changed"]], ["1"])
        summary, _ = self.run_plan(plan)
        self.assertEqual(summary["ready_packs"], 2)
        self.assertEqual(self.requests, [])

    def test_corrupt_preview_is_repaired_without_touching_other_pack(self):
        self.initial()
        (self.state / "previews/1.webp").write_bytes(b"corrupt")
        plan = self.plan()
        self.assertEqual(plan["changed_count"], 1)
        self.run_plan(plan)
        state = preview.load_state(self.state)
        self.assertTrue(preview.valid_preview(self.state, state["packs"]["1"], "1"))

    def test_site_only_change_publishes_without_redrawing_images(self):
        self.initial()
        (self.site / "app.js").write_text("document.title = 'New';")
        self.requests.clear()
        plan = self.plan()
        self.assertTrue(plan["needs_publish"])
        self.assertEqual(plan["changed_count"], 0)
        self.run_plan(plan)
        self.assertEqual(self.requests, [])
        self.assertTrue((self.output / "app.js").exists())

    def test_existing_valid_selected_image_is_reused(self):
        self.catalog["files"] = [self.catalog["files"][1]]
        image_path = self.root / "images/2/example.png"
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(self.image_bytes[self.url("green")])
        self.selected = [{
            "pack_key": "2", "items": [{
                "source_url": self.url("green"), "path": "images/2/example.png",
                "sha256": preview.file_hash(image_path),
            }],
        }]
        self.write_snapshot()
        summary, _ = self.run_plan(self.plan())
        self.assertEqual(summary["ready_packs"], 1)
        self.assertEqual(self.requests, [])
        catalog = preview.read_json(self.output / "catalog.json")
        self.assertTrue(catalog["packs"][0]["mirrored"])
        self.assertTrue(catalog["packs"][0]["links"]["cdn"].endswith("/packs/2/cdn.json"))

    def test_size_limit_is_checked_before_persistent_state_changes(self):
        self.initial()
        before = (self.state / "state.json").read_bytes()
        plan = self.plan()
        with self.assertRaisesRegex(preview.PreviewError, "above"):
            preview.assemble(self.root, self.plan_path, self.state, self.root / "no-results",
                             self.site, self.root / "too-large", max_site_bytes=1)
        self.assertEqual((self.state / "state.json").read_bytes(), before)
        self.assertFalse((self.root / "too-large").exists())

    def test_corrupt_persistent_state_is_not_treated_as_a_fresh_empty_catalog(self):
        self.state.mkdir()
        (self.state / "state.json").write_text('{"schema_version":999,"packs":{}}')
        with self.assertRaisesRegex(preview.PreviewError, "Unrecognized"):
            self.plan()

    def test_only_pack_filter_is_safe_for_separate_qa_state(self):
        plan = self.plan(only_packs=["2"])
        self.assertEqual([row["pack_key"] for row in plan["packs"]], ["2"])
        self.assertEqual(plan["changed_count"], 1)
        self.run_plan(plan)
        with self.assertRaisesRegex(preview.PreviewError, "separate"):
            self.plan(only_packs=["1"])

    def test_source_changed_after_plan_is_not_rendered_as_the_old_snapshot(self):
        plan = self.plan()
        self.catalog["files"][0]["data"]["emote"][0]["text"] = "changed"
        self.write_snapshot()
        summary, _ = self.run_plan(plan)
        self.assertEqual(summary["pending_packs"], 1)
        self.assertEqual(summary["failed_packs"], 1)

    def test_failing_shard_leaves_atomic_progress_for_completed_packs(self):
        plan = preview.build_plan(self.root, self.state, self.plan_path, shards=1)
        original = preview.contact_sheet
        calls = []
        def interrupted(pack, thumbnails):
            calls.append(pack["pack_key"])
            if len(calls) == 2:
                raise KeyboardInterrupt()
            return original(pack, thumbnails)
        target = self.root / "interrupted"
        with patch.object(preview, "download_bytes", side_effect=self.download), \
                patch.object(preview, "contact_sheet", side_effect=interrupted), redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                preview.render_shard(self.root, self.plan_path, 0, self.cache, target, workers=2)
        checkpoint = preview.read_json(target / "result.json")
        self.assertEqual([row["pack_key"] for row in checkpoint["successful"]], ["1"])
        self.assertTrue(preview.valid_preview(target, checkpoint["successful"][0], "1"))


class ImageTests(unittest.TestCase):
    def test_transparency_is_preserved_in_thumbnail_and_composited_on_white(self):
        thumbnail = preview.make_thumbnail(png((255, 0, 0, 128), (4, 4)))
        self.assertEqual(thumbnail.mode, "RGBA")
        self.assertEqual(thumbnail.getpixel((0, 0))[3], 0)
        self.assertEqual(thumbnail.getpixel((48, 48)), (255, 0, 0, 128))
        content, _, _ = preview.contact_sheet({"id": "1"}, [thumbnail])
        with Image.open(io.BytesIO(content)) as sheet:
            color = sheet.convert("RGB").getpixel((20 + 56, 20 + 38 + 6 + 48))
        self.assertGreater(color[0], 220)
        self.assertTrue(90 < color[1] < 175)

    def test_gif_uses_first_frame(self):
        first = Image.new("RGBA", (4, 4), "red")
        second = Image.new("RGBA", (4, 4), "blue")
        content = io.BytesIO()
        first.save(content, "GIF", save_all=True, append_images=[second], duration=100, loop=0)
        thumbnail = preview.make_thumbnail(content.getvalue())
        self.assertEqual(thumbnail.getpixel((48, 48))[:3], (255, 0, 0))

    def test_pixel_and_byte_limits_are_enforced(self):
        with patch.object(preview, "MAX_IMAGE_PIXELS", 4):
            with self.assertRaisesRegex(preview.PreviewError, "pixel"):
                preview.make_thumbnail(png("red", (3, 2)))
        with patch.object(preview, "MAX_IMAGE_BYTES", 2):
            with self.assertRaisesRegex(preview.PreviewError, "size"):
                preview.make_thumbnail(b"not an image")
        with self.assertRaises(preview.PreviewError):
            preview.make_thumbnail(b"not an image")

    def test_image_hosts_and_redirects_are_restricted(self):
        self.assertEqual(preview.image_url("http://i0.hdslb.com/bfs/emote/a.png"),
                         "https://i0.hdslb.com/bfs/emote/a.png")
        for url in ["https://evilhdslb.com/a.png", "https://i0.hdslb.com.evil.example/a.png",
                    "https://127.0.0.1/a.png", "https://u:p@i0.hdslb.com/a.png",
                    "https://i0.hdslb.com:8443/a.png"]:
            with self.subTest(url=url), self.assertRaises(preview.PreviewError):
                preview.image_url(url)

    def test_partial_and_truncated_http_responses_are_not_accepted(self):
        for response in [fake_response(status=206), fake_response(data=b"abc", length=10)]:
            with patch.object(preview, "download_opener", return_value=Mock(open=Mock(return_value=response))):
                with self.assertRaises(preview.PreviewError):
                    preview.download_bytes("https://i0.hdslb.com/a.png", retries=0)

    def test_incomplete_read_is_retried_without_cookie_or_referer_headers(self):
        response = fake_response(error=IncompleteRead(b"a", 2))
        success = fake_response(data=b"abc")
        opener = Mock()
        opener.open.side_effect = [response, success]
        with patch.object(preview, "download_opener", return_value=opener), patch.object(preview.time, "sleep"):
            self.assertEqual(preview.download_bytes("https://i0.hdslb.com/a.png", retries=1), b"abc")
        self.assertEqual(opener.open.call_count, 2)
        for call in opener.open.call_args_list:
            headers = {key.lower(): value for key, value in call.args[0].header_items()}
            self.assertNotIn("cookie", headers)
            self.assertNotIn("referer", headers)


if __name__ == "__main__":
    unittest.main()
