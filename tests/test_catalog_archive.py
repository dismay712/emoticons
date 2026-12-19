"""上游目录归档读取测试；只使用内存 ZIP 和 HTTP mock，不访问网络。"""

from io import BytesIO
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler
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

        def request(url, timeout=30, *, github_api=False):
            calls.append(url)
            self.assertEqual(github_api, url == API_URL)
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

    def test_only_commit_lookup_gets_token_and_redirects_do_not_inherit_it(self):
        payload = archive([("list/1.json", encode(pack(1)))])
        responses = [
            Response(encode({"sha": COMMIT}), "application/json"),
            Response(payload, "application/zip"),
            Response(encode(pack(2)), "application/json"),
            Response(b"image", "image/png"),
        ]
        with (
            patch.dict(sync.os.environ, {"GITHUB_TOKEN": "test-token"}),
            patch.object(sync, "urlopen", side_effect=responses) as send,
        ):
            self.assertEqual(sync.fetch_upstream_catalog(self.config)["commit"], COMMIT)
            sync.get_source(API_URL)  # 配置中的额外 JSON 源不应使用令牌。
            sync.request("https://i0.hdslb.com/image.png").close()
        lookup, *others = [item.args[0] for item in send.call_args_list]
        self.assertEqual(lookup.full_url, API_URL)
        self.assertEqual(lookup.get_header("Authorization"), "Bearer test-token")
        redirected = HTTPRedirectHandler().redirect_request(
            lookup, None, 302, "Found", {}, "https://example.org/redirect")
        for req in [redirected, *others]:
            self.assertFalse(req.has_header("Authorization"))

    def test_anonymous_lookup_and_invalid_origin(self):
        with patch.dict(sync.os.environ, {"GITHUB_TOKEN": ""}), patch.object(sync, "urlopen") as send:
            sync.request(API_URL, github_api=True)
            self.assertFalse(send.call_args.args[0].has_header("Authorization"))
            with self.assertRaises(sync.SyncError):
                sync.request("https://api.github.com.example.org/", github_api=True)
            send.assert_called_once()

    def test_rate_limit_waits_for_github_before_retrying(self):
        for code, reason, headers, body, delay in [
            (403, "rate limit exceeded", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1010"}, b"", 11),
            (429, "Too Many Requests", {"Retry-After": "7"}, b"", 7),
            (403, "Forbidden", {}, b'{"message":"You have exceeded a secondary rate limit."}', 60),
        ]:
            error = HTTPError(API_URL, code, reason, headers, BytesIO(body))
            ok = Response(encode({"sha": COMMIT}), "application/json")
            with (
                self.subTest(code=code, reason=reason),
                patch.object(sync, "urlopen", side_effect=[error, ok]),
                patch.object(sync.time, "time", return_value=1000),
                patch.object(sync.time, "sleep") as sleep,
            ):
                self.assertEqual(sync.get_source(API_URL, github_api=True)["sha"], COMMIT)
                sleep.assert_called_once_with(delay)

    def test_repeated_rate_limit_without_headers_stops_after_two_retries(self):
        errors = [HTTPError(API_URL, 403, "rate limit exceeded", {}, BytesIO()) for _ in range(3)]
        with (
            patch.object(sync, "urlopen", side_effect=errors) as send,
            patch.object(sync.time, "sleep") as sleep,
            self.assertRaisesRegex(sync.SyncError, "GitHub API 限流"),
        ):
            sync.get_source(API_URL, github_api=True)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(60), call(120)])

    def test_no_retry_for_permissions_or_when_reset_is_too_far_away(self):
        for headers, expected in [({}, HTTPError), ({"Retry-After": "3600"}, sync.SyncError)]:
            error = HTTPError(API_URL, 403, "Forbidden", headers, BytesIO(b"permission denied"))
            with (
                self.subTest(headers=headers),
                patch.object(sync, "urlopen", side_effect=error) as send,
                patch.object(sync.time, "sleep") as sleep,
            ):
                with self.assertRaises(expected):
                    sync.get_source(API_URL, github_api=True)
                send.assert_called_once()
                sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
