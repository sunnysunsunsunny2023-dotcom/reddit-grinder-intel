"""Monid 免费 Reddit API 拉取模块（可选数据源后端）。

背景（RGI-0xx）：
- 服务器数据中心 IP 对 Reddit 公开 JSON 端点长期 403，现有 RSS 端点可用但
  缺少 score / upvote_ratio / num_comments（热度字段为 0 占位）。
- Monid（https://monid.ai）提供免费 Reddit 读接口（/free/reddit/*）：
  - /free/reddit/search            搜索帖子（每次最多 10 帖）
  - /free/reddit/subreddit-posts   浏览子版块（每次最多 25 帖）
  - /free/reddit/post              读帖子正文（≤1000 字符）
  - /free/reddit/comments          读评论（每次最多 25 条）
  - /free/reddit/user              用户资料
  免费额度：50 次/小时、200 次/天（社交 API 三平台共享），UTC 0 点重置。
  返回数据含 score / commentCount 等热度字段，可补齐 RSS 缺失。

设计：
- 与 RedditFetcher 同构（fetch_new_posts / search_posts / fetch_comments），
  由 build_fetcher_from_env() 在配置 REDDIT_MONID_API_KEY 时切换。
- 持有一个 fallback fetcher（现有 RedditFetcher）：Monid 调用失败或额度耗尽时
  自动降级，不影响现有监控稳定性。
- API key 从环境变量读取（服务器 .env），不写入代码/仓库。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

import requests

from .reddit_fetcher import RedditFetchError

logger = logging.getLogger(__name__)

MONID_RUN_URL = "https://api.monid.ai/v1/run"
# provider slug 必须与 discover 返回一致（2026-12-13 实测确认：免费 Reddit 端点
# 挂在 sft / Simple Free Tools 下，不是 "monid"）
DEFAULT_PROVIDER = "sft"


def _first(d: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按顺序取第一个存在的键（兼容不同字段命名）。"""
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _strip_t3(post_id: str) -> str:
    if post_id and post_id.startswith("t3_"):
        return post_id[len("t3_"):]
    return post_id


def _iso_to_epoch(v: Any) -> Any:
    """把时间值归一为 epoch 秒（与 Reddit JSON created_utc 同构）。

    Monid sft 返回 postedAt/createdAt 为 ISO 字符串（如
    "2026-12-13T07:05:24.000Z"），而 scheduler 下游 parse_post 的
    _epoch_to_utc 只认 epoch 秒，直接透传 ISO 会导致 created_utc=None、
    NOT NULL 约束失败（2026-12-13 CI 实测）。epoch 数字/纯数字字符串原样保留。
    """
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        if s.replace(".", "", 1).isdigit():
            return int(float(s))
        try:
            import datetime as _dt

            return int(
                _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
                .timestamp()
            )
        except ValueError:
            return None
    return v


def _normalize_post(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把 Monid 返回的帖子 dict 标准化为与 Reddit JSON listing data 兼容的结构。

    兼容多种字段命名（title/postTitle、selftext/content、created_utc/createdAt、
    score/upvotes、num_comments/commentCount、permalink/url）。
    """
    raw = raw or {}
    # Monid/TikHub 常见包裹：{"post": {...}} 或直接字段
    if isinstance(raw.get("post"), dict):
        raw = raw["post"]
    post_id = _strip_t3(str(_first(raw, "id", "post_id", "postId", default="") or ""))
    permalink = str(_first(raw, "permalink", "url", default="") or "")
    if permalink and not permalink.startswith("/") and "reddit.com" not in permalink:
        permalink = "/" + permalink.lstrip("/")
    # author 可能是字符串（Reddit JSON）或对象 {"handle": "...", "displayName": ...}（Monid sft）
    author = _first(raw, "author", "username", default="") or ""
    if isinstance(author, dict):
        author = author.get("handle") or author.get("displayName") or ""
    return {
        "id": post_id,
        "title": _first(raw, "title", "postTitle", "name", default="") or "",
        "selftext": _first(
            raw, "selftext", "body", "content", "text", "markdown",
            default="",
        ) or "",
        "created_utc": _iso_to_epoch(
            _first(
                raw, "created_utc", "created", "createdAt", "postedAt", "timestamp",
                default=None,
            ),
        ),
        "score": _first(
            raw, "score", "upvotes", "ups", "upvoteCount", "likes", default=0,
        ) or 0,
        "upvote_ratio": _first(raw, "upvote_ratio", "upvoteRatio", default=None),
        "num_comments": _first(
            raw, "num_comments", "commentCount", "comments", "numComments", default=0,
        ) or 0,
        "permalink": permalink,
        "link_flair_text": _first(raw, "link_flair_text", "flair", "flairText", default=None),
        "subreddit": _first(raw, "subreddit", "subredditName", default=""),
        "author": author,
        "raw_json": {"source": "monid", **raw},
    }


def _normalize_comment(raw: Dict[str, Any], post_id: str) -> Dict[str, Any]:
    """把 Monid 返回的评论 dict 标准化为 reddit_comments 行结构。

    sft /free/reddit/comments 返回字段（2026-12-13 实测）：
    id/author/text/likes/replies/postedAt/parentId/depth。
    """
    raw = raw or {}
    comment_id = str(_first(raw, "id", "comment_id", default="") or "")
    author = _first(raw, "author", "username", default="") or ""
    if isinstance(author, dict):
        author = author.get("handle") or author.get("displayName") or ""
    return {
        "comment_id": comment_id,
        "post_id": post_id,
        "body": _first(raw, "text", "body", "content", "markdown", default="") or "",
        "score": _first(raw, "likes", "score", "upvotes", "ups", default=0) or 0,
        "created_utc": _iso_to_epoch(
            _first(
                raw, "postedAt", "created_utc", "created", "createdAt", "timestamp",
                default=None,
            ),
        ),
        "depth": _first(raw, "depth", "level", default=0) or 0,
        "raw_json": {"source": "monid", **raw},
    }


class MonidRedditFetcher:
    """从 Monid 免费 Reddit API 拉取帖子/评论（可选后端，带 fallback）。"""

    def __init__(
        self,
        api_key: str,
        provider: str = DEFAULT_PROVIDER,
        timeout: int = 30,
        sleep_seconds: float = 1.0,
        fallback: Optional[Any] = None,
        session: Optional[requests.Session] = None,
    ) -> None:
        if not api_key:
            raise ValueError("REDDIT_MONID_API_KEY 不能为空")
        self.api_key = api_key
        self.provider = provider
        self.timeout = timeout
        self.sleep_seconds = sleep_seconds
        self.fallback = fallback
        self._session = session or requests.Session()

    # ---------- 通用调用 ----------

    def _run(self, endpoint: str, input_: Dict[str, Any]) -> Any:
        """POST /v1/run 调用 Monid 端点，返回解析后的 JSON。

        Monid /v1/run 要求 input 嵌套在 body/queryParams/pathParams 中
        （2026-12-13 实测确认：平铺字段会被忽略，返回空结果）。
        """
        payload = {
            "provider": self.provider,
            "endpoint": endpoint,
            "input": {
                "body": input_,
                "queryParams": {},
                "pathParams": {},
            },
        }
        try:
            resp = self._session.post(
                MONID_RUN_URL,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise RedditFetchError(f"Monid {endpoint} request failed: {exc}") from exc
        if resp.status_code == 401:
            raise RedditFetchError(f"Monid {endpoint} 401: API key 无效或已过期")
        if resp.status_code == 429:
            raise RedditFetchError(f"Monid {endpoint} 429: 免费额度耗尽（50次/时，200次/天）")
        if resp.status_code != 200:
            raise RedditFetchError(
                f"Monid {endpoint} returned {resp.status_code}: {resp.text[:200]}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise RedditFetchError(f"Monid {endpoint} invalid JSON: {exc}") from exc

    @staticmethod
    def _extract_posts(resp: Any) -> List[Dict[str, Any]]:
        """从 Monid 响应中提取帖子列表（兼容 output.posts/data.posts/children 等结构）。"""
        if isinstance(resp, list):
            return resp
        if not isinstance(resp, dict):
            return []
        # /v1/run 统一包裹：{"status":"COMPLETED","output":{...}}
        output = resp.get("output")
        if isinstance(output, dict):
            for key in ("posts", "results", "items", "children"):
                v = output.get(key)
                if isinstance(v, list):
                    return v
            post = output.get("post")
            if isinstance(post, dict):
                return [post]
        for key in ("posts", "results", "items"):
            v = resp.get(key)
            if isinstance(v, list):
                return v
        data = resp.get("data")
        if isinstance(data, dict):
            for key in ("posts", "results", "items", "children"):
                v = data.get(key)
                if isinstance(v, list):
                    return v
            post = data.get("post")
            if isinstance(post, dict):
                return [post]
        children = resp.get("children")
        if isinstance(children, list):
            return [c.get("post", c) if isinstance(c, dict) else c for c in children]
        return []

    def _throttle(self) -> None:
        if self.sleep_seconds > 0:
            time.sleep(self.sleep_seconds)

    # ---------- 与 RedditFetcher 同构的公开接口 ----------

    def fetch_new_posts(
        self, subreddit: str, limit: int = 25, after: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """浏览 subreddit 帖子（Monid 每次最多 25 帖；limit>25 需分页，暂单次拉取）。"""
        try:
            input_ = {"subreddit": subreddit, "sort": "new", "limit": min(limit, 25)}
            if after:
                input_["after"] = after
            resp = self._run("/free/reddit/subreddit-posts", input_)
            posts = [_normalize_post(p) for p in self._extract_posts(resp)]
            logger.info("Monid fetched %d posts from r/%s (subreddit-posts)", len(posts), subreddit)
            self._throttle()
            return posts
        except RedditFetchError as exc:
            if self.fallback is not None:
                logger.warning("Monid subreddit-posts failed, fallback RSS/JSON: %s", exc)
                return self.fallback.fetch_new_posts(subreddit, limit=limit, after=after)
            raise

    def search_posts(
        self, query: str, subreddit: str, limit: int = 25, sort: str = "new"
    ) -> List[Dict[str, Any]]:
        """按关键词搜索帖子（Monid 每次最多 10 帖）。

        注意：sft /free/reddit/search 只接受 query/limit/postedWithin
        （2026-12-13 inspect 实测：传 q/subreddit/sort 会 400），
        且为全局搜索不限定 subreddit；跨版结果由 scheduler 的
        monitored_subreddits 白名单过滤。
        """
        try:
            input_ = {
                "query": query,
                "limit": min(limit, 10),
            }
            resp = self._run("/free/reddit/search", input_)
            posts = [_normalize_post(p) for p in self._extract_posts(resp)]
            logger.info("Monid searched %d posts r/%s q=%r (search)", len(posts), subreddit, query)
            self._throttle()
            return posts
        except RedditFetchError as exc:
            if self.fallback is not None:
                logger.warning("Monid search failed, fallback RSS/JSON: %s", exc)
                return self.fallback.search_posts(query, subreddit, limit=limit, sort=sort)
            raise

    def fetch_comments(self, post_id: str, limit: int = 25) -> List[Dict[str, Any]]:
        """按 post_id 拉取评论（Monid 每次最多 25 条），返回可入库行。

        注意：sft /free/reddit/comments 只接受 post（URL 或 id）/limit
        （2026-12-13 inspect 实测：传 post_id 会 400），返回字段为
        id/author/text/likes/replies/postedAt/parentId/depth，需
        _normalize_comment 映射为 reddit_comments 行结构。
        """
        post_id = _strip_t3(str(post_id))
        try:
            resp = self._run(
                "/free/reddit/comments",
                {"post": post_id, "limit": min(limit, 25)},
            )
            comments = [
                _normalize_comment(c, post_id)
                for c in self._extract_comments(resp)
            ]
            logger.info("Monid fetched %d comments for post %s", len(comments), post_id)
            self._throttle()
            return comments
        except RedditFetchError as exc:
            if self.fallback is not None and hasattr(self.fallback, "fetch_comments"):
                logger.warning("Monid comments failed, fallback: %s", exc)
                from .comments import CommentsFetcher

                return CommentsFetcher(self.fallback).fetch_comments(post_id)
            raise

    @staticmethod
    def _extract_comments(resp: Any) -> List[Dict[str, Any]]:
        """从 Monid 响应中提取评论列表（兼容 output.comments/comments/items/data.comments 等）。"""
        if isinstance(resp, list):
            return resp
        if not isinstance(resp, dict):
            return []
        # /v1/run 统一包裹：{"status":"COMPLETED","output":{...}}
        output = resp.get("output")
        if isinstance(output, dict):
            for key in ("comments", "items", "results"):
                v = output.get(key)
                if isinstance(v, list):
                    return v
        for key in ("comments", "items", "results"):
            v = resp.get(key)
            if isinstance(v, list):
                return v
        data = resp.get("data")
        if isinstance(data, dict):
            for key in ("comments", "items", "results"):
                v = data.get(key)
                if isinstance(v, list):
                    return v
        return []
