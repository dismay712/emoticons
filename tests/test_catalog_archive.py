"""上游目录归档读取测试；只使用内存 ZIP 和 HTTP mock，不访问网络。"""

from io import BytesIO
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync.py"
SPEC = importlib.util.spec_from_file_location("emoticons_catalog_sync", SCRIPT)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)

COMMIT = "a" * 40
REPOSITORY = "lrhtony/BiliEmoji-cron"
PREFIX = f"BiliEmoji-cron-{COMMIT}"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/commits/master"
ARCHIVE_URL = f"https://codeload.github.com/{REPOSITORY}/zip/{COMMIT}"


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def pack(number):
    return {
        "id": number,
        "text": f"表情包{number}",
        "emote": [{"text": "微笑", "url": f"https://i0.hdslb.com/bfs/emote/test-{number}.png"}],
    }


def archive(members):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as output:
        for relative, payload in members:
            output.writestr(f"{PREFIX}/{relative}", payload)
    return stream.getvalue()


class Response(BytesIO):
    def __init__(self, body, content_type):
        super().__init__(body)
        self.status = 200
        self.headers = {"Content-Length": str(len(body)), "Content-Type": content_type}


class CatalogArchiveTests(unittest.TestCase):
    def setUp(self):
        self.config = {"upstream": {
            "repository": REPOSITORY, "ref": "master", "directory": "list",
        }}

    def run_fetch(self, payload):
        calls = []

        def request(url, timeout=30):
            calls.append(url)
            if url == API_URL:
                return Response(encode({"sha": COMMIT}), "application/json")
            if url == ARCHIVE_URL:
                return Response(payload, "application/zip")
            self.fail(f"不应访问图片或逐个源文件：{url}")

        with patch.object(sync, "request", side_effect=request):
            result = sync.fetch_upstream_catalog(self.config)
        self.assertEqual(calls, [API_URL, ARCHIVE_URL])
        return result

    def test_commit_snapshot_includes_more_than_one_thousand_json_files_without_image_requests(self):
        expected = {f"{number}-表情包{number}.json": pack(number) for number in range(1, 1006)}
        members = [(f"list/{filename}", encode(data)) for filename, data in expected.items()]
        members.extend([
            ("README.md", b"This is documentation, not JSON."),
            ("docs/example.json", encode(pack(9999))),
        ])
        result = self.run_fetch(archive(members))

        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["repository"], REPOSITORY)
        self.assertEqual(result["ref"], "master")
        self.assertEqual(result["commit"], COMMIT)
        self.assertEqual(result["directory"], "list")
        files = result["files"]
        self.assertEqual(len(files), 1005)
        self.assertEqual({item["file"] for item in files}, set(expected))
        self.assertEqual({item["file"]: item["data"] for item in files}, expected)

    def test_invalid_json_fails_instead_of_returning_a_partial_catalog(self):
        payload = archive([
            ("list/1-有效.json", encode(pack(1))),
            ("list/2-损坏.json", b'{"id": 2, broken'),
        ])
        with self.assertRaises(sync.SyncError):
            self.run_fetch(payload)

    def test_archive_without_the_configured_directory_is_not_an_empty_success(self):
        payload = archive([("other/1-表情包.json", encode(pack(1)))])
        with self.assertRaises(sync.SyncError):
            self.run_fetch(payload)


if __name__ == "__main__":
    unittest.main()
