# -*- coding: utf-8 -*-
"""Monid 免费 Reddit API 后端单元测试（mock requests，不触真实网络）。"""
from unittest.mock import MagicMock, patch

import pytest

from collector.monid_fetcher import (
    MONID_RUN_URL,
    MonidRedditFetcher,
    _normalize_comment,
    _normalize_post,
)
from collector.reddit_fetcher import RedditFetchError, build_fetcher_from_env


def _mk_fetcher(fallback=None):
    return MonidRedditFetcher(
        api_key="test-key", provider="sft", sleep_seconds=0,
        fallback=fallback,
    )


class TestNormalizePost:
    def test_monid_style_fields(self):
        raw = {
            "id": "t3_1abc",
            "postTitle": "Hello World",
            "content": "body text",
            "score": 42,
            "commentCount": 7,
            "permalink": "https://www.reddit.com/r/x/comments/1abc/hello/",
            "createdAt": "2026-12-01T10:00:00Z",
            "subredditName": "pourover",
        }
        p = _normalize_post(raw)
        assert p["id"] == "1abc"
        assert p["title"] == "Hello World"
        assert p["selftext"] == "body text"
        assert p["score"] == 42
        assert p["num_comments"] == 7
        assert p["created_utc"] == 1796119200  # 2026-12-01T10:00:00Z → epoch
        assert p["subreddit"] == "pourover"

    def test_sft_style_fields(self):
        # 2026-12-13 实测 sft /free/reddit/subreddit-posts 响应结构
        raw = {
            "id": "1yjove7",
            "url": "https://www.reddit.com/r/pourover/comments/1yjove7/solo/",
            "author": {"handle": "coffee_addict-12", "displayName": None},
            "title": "Solo Brewer has a Built in MeloDrip holder?",
            "subreddit": "pourover",
            "text": "body text",
            "likes": 2,
            "comments": 0,
            "postedAt": "2026-12-13T07:05:24.000Z",
            "thumbnailUrl": None,
        }
        p = _normalize_post(raw)
        assert p["id"] == "1yjove7"
        assert p["score"] == 2
        assert p["num_comments"] == 0
        assert p["created_utc"] == 1797145524  # 2026-12-13T07:05:24.000Z → epoch
        assert p["author"] == "coffee_addict-12"
        # Monid sft 返回完整 URL（含 reddit.com），代码保留原样供下游直接使用
        assert p["permalink"] == "https://www.reddit.com/r/pourover/comments/1yjove7/solo/"
        assert p["selftext"] == "body text"

    def test_reddit_style_fields(self):
        raw = {
            "id": "1abc",
            "title": "T",
            "selftext": "S",
            "score": 10,
            "num_comments": 3,
            "permalink": "/r/pourover/comments/1abc/t/",
            "created_utc": 1700000000,
        }
        p = _normalize_post(raw)
        assert p["id"] == "1abc"
        assert p["created_utc"] == 1700000000
        assert p["permalink"] == "/r/pourover/comments/1abc/t/"

    def test_wrapped_post_object(self):
        p = _normalize_post({"post": {"id": "t3_9", "title": "W", "score": 5}})
        assert p["id"] == "9"
        assert p["title"] == "W"

    def test_iso_time_to_epoch_for_downstream(self):
        # 2026-12-13 CI 实测：Monid postedAt 为 ISO 字符串，透传会导致
        # scheduler.parse_post(_epoch_to_utc) 返回 None → NOT NULL 失败。
        # _normalize_post 必须把时间归一为 epoch 秒。
        raw = {
            "id": "1yjove7",
            "title": "T",
            "postedAt": "2026-12-13T07:05:24.000Z",
        }
        p = _normalize_post(raw)
        assert p["created_utc"] == 1797145524
        # parse_post 下游能正确转回 UTC 文本
        from collector.parser import parse_post

        row = parse_post(p, "pourover")
        assert row["created_utc"] is not None
        assert row["created_utc"].startswith("2026-12-13T07:05:24")

    def test_empty(self):
        p = _normalize_post({})
        assert p["id"] == ""
        assert p["score"] == 0


class TestNormalizeComment:
    def test_sft_style(self):
        # 2026-12-13 实测 sft /free/reddit/comments 响应结构
        raw = {
            "author": "HenrJackyson",
            "depth": 0,
            "id": "19u1qlkp2lkud",
            "likes": 7,
            "parentId": None,
            "postedAt": "2026-12-13T06:21:24.000Z",
            "replies": 1,
            "text": "Mabo Coffee, La Cabra",
        }
        row = _normalize_comment(raw, "1yjo0a9")
        assert row["comment_id"] == "19u1qlkp2lkud"
        assert row["post_id"] == "1yjo0a9"
        assert row["body"] == "Mabo Coffee, La Cabra"
        assert row["score"] == 7
        assert row["created_utc"] == 1797142884
        assert row["depth"] == 0

    def test_author_dict(self):
        row = _normalize_comment(
            {"id": "c1", "author": {"handle": "u2", "displayName": "U2"},
             "text": "x", "postedAt": "2026-12-13T07:05:24.000Z"}, "p1")
        # author 不单独入库（reddit_comments 无 author 列），保留在 raw_json
        assert row["comment_id"] == "c1"
        assert row["raw_json"]["author"]["handle"] == "u2"

    def test_empty(self):
        row = _normalize_comment({}, "p1")
        assert row["comment_id"] == ""
        assert row["body"] == ""
        assert row["score"] == 0


class TestRun:
    def test_request_shape(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"output": {"posts": []}}
        with patch.object(f._session, "post", return_value=resp) as m:
            f._run("/free/reddit/search", {"q": "geimori"})
        m.assert_called_once_with(
            MONID_RUN_URL,
            json={
                "provider": "sft",
                "endpoint": "/free/reddit/search",
                "input": {
                    "body": {"q": "geimori"},
                    "queryParams": {},
                    "pathParams": {},
                },
            },
            headers={"Authorization": "Bearer test-key", "Content-Type": "application/json"},
            timeout=30,
        )

    def test_401(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 401
        with patch.object(f._session, "post", return_value=resp):
            with pytest.raises(RedditFetchError, match="401"):
                f._run("/free/reddit/search", {})

    def test_429(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 429
        with patch.object(f._session, "post", return_value=resp):
            with pytest.raises(RedditFetchError, match="429"):
                f._run("/free/reddit/search", {})


class TestFetchNewPosts:
    def test_success(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "status": "COMPLETED",
            "output": {
                "subreddit": "pourover",
                "posts": [
                    {"id": "t3_aa", "title": "P1", "likes": 9, "comments": 2},
                    {"id": "t3_bb", "title": "P2", "likes": 1},
                ],
            },
        }
        with patch.object(f._session, "post", return_value=resp) as m:
            posts = f.fetch_new_posts("pourover", limit=25)
        assert len(posts) == 2
        assert posts[0]["id"] == "aa"
        assert posts[0]["score"] == 9
        body = m.call_args.kwargs["json"]
        assert body["endpoint"] == "/free/reddit/subreddit-posts"
        assert body["input"]["body"]["subreddit"] == "pourover"
        assert body["input"]["body"]["limit"] == 25

    def test_limit_capped_at_25(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"output": {"posts": []}}
        with patch.object(f._session, "post", return_value=resp) as m:
            f.fetch_new_posts("pourover", limit=100)
        assert m.call_args.kwargs["json"]["input"]["body"]["limit"] == 25

    def test_fallback_on_error(self):
        fallback = MagicMock()
        fallback.fetch_new_posts.return_value = [{"id": "r1"}]
        f = _mk_fetcher(fallback=fallback)
        resp = MagicMock()
        resp.status_code = 500
        resp.text = "boom"
        with patch.object(f._session, "post", return_value=resp):
            posts = f.fetch_new_posts("pourover")
        assert posts == [{"id": "r1"}]
        fallback.fetch_new_posts.assert_called_once()


class TestSearchPosts:
    def test_success(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"output": {"results": [{"id": "t3_c", "title": "S1", "likes": 3}]}}
        with patch.object(f._session, "post", return_value=resp) as m:
            posts = f.search_posts("geimori OR gu64", "pourover")
        assert posts[0]["id"] == "c"
        assert m.call_args.kwargs["json"]["endpoint"] == "/free/reddit/search"
        # sft search 只接受 query/limit/postedWithin（2026-12-13 inspect 实测）
        assert m.call_args.kwargs["json"]["input"]["body"]["query"] == "geimori OR gu64"
        assert "subreddit" not in m.call_args.kwargs["json"]["input"]["body"]
        assert "sort" not in m.call_args.kwargs["json"]["input"]["body"]

    def test_limit_capped_at_10(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"output": {"results": []}}
        with patch.object(f._session, "post", return_value=resp) as m:
            f.search_posts("q", "pourover", limit=100)
        assert m.call_args.kwargs["json"]["input"]["body"]["limit"] == 10

    def test_fallback(self):
        fallback = MagicMock()
        fallback.search_posts.return_value = [{"id": "r2"}]
        f = _mk_fetcher(fallback=fallback)
        resp = MagicMock()
        resp.status_code = 401
        with patch.object(f._session, "post", return_value=resp):
            posts = f.search_posts("q", "pourover", sort="new")
        assert posts == [{"id": "r2"}]


class TestFetchComments:
    def test_success(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "output": {"comments": [
                {"id": "t1_x", "author": "u1", "text": "hi", "likes": 3,
                 "postedAt": "2026-12-13T06:21:24.000Z", "depth": 0},
            ]},
        }
        with patch.object(f._session, "post", return_value=resp) as m:
            rows = f.fetch_comments("t3_1abc")
        assert rows[0]["comment_id"] == "t1_x"
        assert rows[0]["post_id"] == "1abc"
        assert rows[0]["body"] == "hi"
        assert rows[0]["score"] == 3
        assert rows[0]["created_utc"] == 1797142884  # 2026-12-13T06:21:24.000Z
        assert rows[0]["depth"] == 0
        # sft comments 只接受 post（URL 或 id）/limit（2026-12-13 inspect 实测）
        assert m.call_args.kwargs["json"]["input"]["body"]["post"] == "1abc"
        assert "post_id" not in m.call_args.kwargs["json"]["input"]["body"]

    def test_strips_t3(self):
        f = _mk_fetcher()
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"output": {"comments": []}}
        with patch.object(f._session, "post", return_value=resp) as m:
            f.fetch_comments("1abc")
        assert m.call_args.kwargs["json"]["input"]["body"]["post"] == "1abc"


class TestBuildFromEnv:
    def test_monid_when_key_set(self):
        with patch.dict("os.environ", {"REDDIT_MONID_API_KEY": "k123"}, clear=False):
            f = build_fetcher_from_env()
        assert isinstance(f, MonidRedditFetcher)
        assert f.fallback is not None

    def test_legacy_when_no_key(self):
        with patch.dict("os.environ", {}, clear=True):
            from collector.reddit_fetcher import RedditFetcher

            f = build_fetcher_from_env()
        assert isinstance(f, RedditFetcher)

    def test_fallback_to_legacy_on_bad_key(self):
        # key 为空格时视为未配置
        with patch.dict("os.environ", {"REDDIT_MONID_API_KEY": "   "}, clear=True):
            from collector.reddit_fetcher import RedditFetcher

            f = build_fetcher_from_env()
        assert isinstance(f, RedditFetcher)
