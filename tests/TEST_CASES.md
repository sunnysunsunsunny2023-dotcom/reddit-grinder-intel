# Reddit Grinder Intelligence — 回归测试记录

> 规则：修 bug → 补 unit/regression 测试 → 更新本文件 → 打 tag → push（GitHub 是唯一资产源）。
> 单元与回归测试全部在 `tests/`（GitHub 管理），CI（deploy.yml）每次 push/workflow_dispatch 先跑 `python -m pytest tests/ -q`，全过才部署。

## 当前状态
- 测试数：**39 项**（2026-09-30 v0.1.8 全绿）
- 运行方式：`python -m pytest tests/ -q`（本地 + CI 一致）

## 已登记 Bug 与回归用例

### RGI-001：analysis-batch HTTP 500 — result dict 未序列化
- **现象**：`analyze_batch` INSERT `analysis_results` 时把 dict 直接绑定 → `sqlite3.ProgrammingError: type 'dict' is not supported`
- **根因**：sqlite3 绑定参数不支持 dict
- **修复**：`analyst/analyzer.py` 对 result 用 `_json.dumps(result, ensure_ascii=False)`
- **回归用例**：`tests/test_analyzer.py::test_analyze_batch_serializes_result_json`
- **版本**：v0.1.1（ef071c0）

### RGI-002：analysis-batch HTTP 500 — created_utc convert_timestamp
- **现象**：`aggregate.query_posts` 读 TIMESTAMP 列触发 `sqlite3.dbapi2.convert_timestamp: val.split(b" ") ValueError: not enough values to unpack (expected 2, got 1)`
- **根因**：`detect_types=PARSE_DECLTYPES` 对 TIMESTAMP 列用 convert_timestamp 解析，要求值含空格（`YYYY-MM-DD HH:MM:SS`）；旧数据存在三种形态：
  1. epoch 整数（integer/real，如 1790755200）
  2. epoch 文本（text `"1790755200"`）
  3. **ISO 文本带 T（text `"2026-09-27T02:42:49"`，服务器真实形态）**——无空格同样触发
- **修复**：`collector/storage.py`
  - `_bind_row` 增加 `_norm_created_utc`：epoch int/float、epoch 文本、ISO 带 T 文本 → naive UTC datetime
  - `_migrate_created_utc`：CASE 两分支（`LIKE '%T%'` → `datetime(replace(T,' '))`；纯数字无空格无连字符 → `datetime(x,'unixepoch')`），幂等
  - 部署时 `deploy/migrate_created_utc.py` 强制迁移（注意 sys.path 需插入仓库根，见 RGI-004）
- **回归用例**：
  - `tests/test_collector.py::test_upsert_posts_created_utc_queryable`（epoch int 绑定）
  - `tests/test_collector.py::test_upsert_posts_created_utc_iso_t_bind`（ISO 带 T 绑定）
  - `tests/test_collector.py::test_migrate_created_utc_old_epoch_rows`（integer + text epoch 迁移）
  - `tests/test_collector.py::test_migrate_created_utc_iso_t_rows`（text ISO 带 T 迁移）
- **版本**：v0.1.2（622cc91）/ v0.1.6（5981244）

### RGI-003：analysis-batch HTTP 502 — DeepSeek 空 content / 非 JSON
- **现象**：`{"detail":"analysis failed: Model output is not valid JSON: "}`（content 为空）或只输出 `{`
- **根因**：服务器 `ANALYZER_MODEL` 配成 reasoner 类模型（deepseek-v4-pro），json_mode 下推理内容占满输出、`content` 为空
- **修复**：
  - GitHub Secret `ANALYZER_MODEL` 改为 **deepseek-chat**（本地全链路验证通过）
  - `analyst/deepseek_client.py`：content 空/None 时明确 `raise DeepSeekError`（带 reasoning 前缀便于排查）
  - `analyst/analyzer.py`：`analyze_batch` 对 DeepSeekError 最多重试 3 次（间隔 2s/4s）
- **回归用例**：
  - `tests/test_analyzer.py::test_analyze_batch_retries_on_empty_content`（第 1 次失败第 2 次成功）
  - `tests/test_analyzer.py::test_analyze_batch_gives_up_after_3_failures`（3 次失败最终抛错，不伪造成功）
- **版本**：v0.1.7（95f42dd）+ Secret 修改

### RGI-004：部署脚本 migrate_created_utc.py ModuleNotFoundError
- **现象**：`python deploy/migrate_created_utc.py` 报 `No module named 'collector'` → `set -e` 中断 job
- **根因**：运行时 sys.path 首项是脚本所在目录 `deploy/`，`from collector.storage import ...` 失败
- **修复**：脚本内 `sys.path.insert(0, repo_root)`；deploy.yml 迁移步骤加 `|| echo` 容错
- **回归用例**：无单测（部署脚本），由 Full verification（workflow_dispatch）覆盖
- **版本**：v0.1.5（4dd344c）

### RGI-005：deploy.yml YAML ScannerError
- **现象**：部署 run 直接 failure，jobs API 返回空
- **根因**：`script: |` 块内多行 `python -c "..."` 内容顶格，破坏 block scalar 缩进
- **修复**：改为独立脚本 `deploy/migrate_created_utc.py` + 一行命令调用
- **回归用例**：无单测（CI 语法解析覆盖），由每次 workflow 解析保证
- **版本**：v0.1.4（71ee6b5）

### RGI-006：Weekly analysis-batch 502 — `KeyError: 'avg_7d'`
- **现象**：`{"detail":"analysis failed: 'avg_7d'"}`（report_type=weekly 必现）
- **根因**：`build_weekly_context` 的 `topic_trends`（demand_trends 结构）只含 `avg_30d`、无 `avg_7d`，而 `_context_md` 渲染 `t['avg_7d']` 直接 KeyError；Full verification 只验过 daily，weekly 从未跑通
- **修复**：
  - `analyst/analyzer.py::build_weekly_context`：补 `series_7d/base7`，demand_trends 每项加 `avg_7d`（7d 日均基线），`baseline_7d` 复用 base7
  - `_context_md` 对 topic_trends 的 `avg_7d/avg_30d` 改为 `t.get(..., '—')` 容错
- **回归用例**：
  - `tests/test_weekly_context.py::test_context_md_tolerates_missing_avg_7d`
  - `tests/test_weekly_context.py::test_build_weekly_context_includes_avg_7d`
- **版本**：v0.2.2

### RGI-007：Coze 渲染 API 路径 404 — `/api/analysis-batch` vs `/api/reddit/analysis-batch`
- **现象**：Coze 侧调 `http://<IP>:8086/api/analysis-batch` 返回 404，真实路由带 `/reddit/` 前缀
- **根因**：main.py 路由定义为 `/api/reddit/analysis-batch`，渲染模块写成了无前缀路径
- **修复**：`coze/render_daily.py::fetch_payload` 改 `api/reddit/analysis-batch`
- **回归用例**：`tests/test_render_daily.py::test_fetch_payload_rejects_non_dict`（HTTP 层）＋真实公网 dry-run 200
- **版本**：v0.2.2

### RGI-008：Weekly analysis-batch 502 — DeepSeek JSON 被 max_tokens 截断
- **现象**：`{"detail":"analysis failed: Model output is not valid JSON: {\n ... \"最大竞品变化\" ...`（weekly 必现，daily 正常）
- **根因**：weekly 输出 6 个板块更长，4096 max_tokens 下 JSON 在末尾被截断、无闭合 `}`，`parse_json_response` 无法容错
- **修复**：`analyst/analyzer.py::analyze_batch` 按 report_type 区分 max_tokens：weekly=8192，daily=4096
- **回归用例**：`tests/test_analyzer.py::test_analyze_batch_weekly_uses_larger_max_tokens`
- **版本**：v0.2.3

### RGI-010：Geimori GU64 帖子漏抓 — new 前100 外历史帖无回溯
- **现象**：r/espresso 帖子「Geimori GU64 Gen 2 got delivered today」（u/sah4r，10-06 发布）完全未入库，日报 Geimori 0 提及；标题含 geimori/gu64 关键词，非关键词漏判
- **根因**：采集器每天 00:30/12:30 只抓 `new.json` 前 100 条（发布后数小时内掉出列表即永久错过），无关键词搜索回溯；评论默认不抓（`fetch_comments=False`），评论内品牌提及全部丢失
- **修复**：
  - `collector/reddit_fetcher.py`：新增 `search_posts()` + `_fetch_search_json()` + `_fetch_search_rss()`（search.json → search RSS fallback，URL 编码 q）
  - `collector/scheduler.py`：`run_once` 支持 `search_keywords`，每 subreddit 抓完 new 后按品牌词（geimori/mywirsh/wirsh/gu63/gu64/gu38/t38）搜索补抓，走同一 dedupe；`_run_search_backfill()` 单关键词失败不阻塞
  - `deploy/reddit-intel-collector.service`：`--comments --search-keywords geimori mywirsh wirsh gu63 gu64 gu38 t38`
  - `deploy/reddit-intel-collector.timer`：每天 2 次 → 每 4 小时（`*-*-* 00/4:00:00`）
  - `collector/comments.py`：评论 JSON 403（数据中心 IP 常见）时 fallback curl 拉取同一 URL
- **回归用例**：
  - `tests/test_collector.py::test_search_posts_rss_prefer`
  - `tests/test_collector.py::test_search_posts_json_fallback`
  - `tests/test_collector.py::test_search_backfill_inserts_and_dedupes`
  - `tests/test_collector.py::test_comments_curl_fallback`
- **版本**：v0.2.5

### RGI-011：搜索补抓线上失败 — search RSS 429/JSON 403 + 返回值类型 bug
- **现象**：v0.2.5 CI full verification 中 `--search-keywords` 全部失败：search RSS 429、search JSON 403；且 `run_once` 抛 `TypeError: can only concatenate list (not "int") to list`，采集器整体退出，评论抓取未执行
- **根因**：
  1. Reddit 对 `/search/` 端点限速严格（实测比 `/new/` 严）：7 个关键词连续请求全部命中 429；且 prefer_rss 分支 RSS 失败后 fallback JSON，JSON 已知 403，白白多打 7 个请求污染限速窗口
  2. `_run_search_backfill()` 返回 `(新帖数量 int, 找到数量 int)`，但 `run_once` 按 `(新帖列表, int)` 解包，`new_posts + search_new_posts` 变成 `list + int` 直接 TypeError
- **修复**：
  - `collector/scheduler.py`：`_run_search_backfill()` 把全部关键词合并为单个 OR 查询（`q=geimori OR mywirsh OR ...`），每 subreddit 只打 1 次搜索请求，返回 `(新帖原始 dict 列表, 搜索到的帖子总数)`；`run_once` 解包列表、`search_new = len(search_new_posts)`，评论抓取直接复用 `new_posts + search_new_posts`
  - `collector/reddit_fetcher.py`：prefer_rss 时 search RSS 失败直接抛错、不再 fallback JSON（避免 403 污染限速窗口）；`_fetch_search_rss()` 对 429 退避 20s 重试一次
  - **第二轮（v0.2.7）**：搜索 RSS 首次 429 → 退避重试成功拉到 98 条，但入库抛 `sqlite3.IntegrityError: NOT NULL constraint failed: reddit_posts.created_utc`——search RSS 部分条目只有 `<updated>` 没有 `<published>`，时间字段缺失。`parse_rss_feed()` 增加 `<updated>` fallback；`_run_search_backfill()` 过滤 created_utc 为 None 的帖子（无时间戳无法纳入窗口统计）
- **回归用例**：
  - `tests/test_collector.py::test_search_backfill_inserts_and_dedupes`（改：OR 合并 + 返回列表断言）
  - `tests/test_collector.py::test_search_backfill_failure_returns_empty_list`（新增：搜索失败不阻塞整体）
  - `tests/test_collector.py::test_search_posts_rss_fail_no_json_fallback`（新增：prefer_rss 失败不再 fallback JSON）
  - `tests/test_collector.py::test_search_rss_429_backoff_retry`（新增：429 退避重试）
  - `tests/test_collector.py::test_parse_rss_feed_updated_fallback`（新增：updated fallback 解析 created_utc）
- **版本**：v0.2.6 → v0.2.7

### RGI-012：Daily 窗口起点漂移 — 边界帖被 9 分钟漏掉（Geimori GU64）
- **现象**：用户反馈 Daily Pulse 无 Geimori 提及，但库内有 Geimori GU64 帖（1x0nzhu created 2026-10-08 11:02:02 UTC）
- **根因**：`_resolve_period`（main.py）把 period_start floor 到整点（11:00），但 `build_daily_context`（aggregate.py）实际查询用 `now - 24h`（不 floor，如 11:11:03）→ created 11:02 的帖在批次元数据窗口内、查询窗口外 → 两天连续漏报（入库 13:37 又晚于当天批次创建 13:25）
- **修复**：
  - `app/aggregate.py`：`build_daily_context` 新增 `start/end` 参数，缺省起点 = `_floor_to_hour(now - 24h)`，与 `_resolve_period` 语义一致
  - `app/main.py`：daily 分支把 `period_start/period_end` 传给 `build_daily_context`，批次元数据与查询窗口完全一致
- **回归用例**：
  - `tests/test_aggregate.py::test_daily_context_window_matches_batch_period`
  - `tests/test_aggregate.py::test_daily_context_default_start_floors_to_hour`
- **版本**：v0.2.8

### RGI-013：Geimori Reply System V2.0 Phase 1 — 评论增量监控 + AI 分类 + draft-reply API
- **需求**：需求文档《Geimori Reddit 智能监控与 AI 回复系统 V2.0》Phase 1 核心闭环（见 docs/Geimori_Reddit_Reply_System_V2.0.md）
- **新增**：
  - `sql/schema.sql`：新增 reply_tasks / reply_drafts / reply_approvals / reply_publications 四张表（UNIQUE(platform,post_id,comment_id) 幂等、status 状态机 CHECK、外键级联），不影响现有 6 张表
  - `collector/comment_watcher.py`：独立增量回扫（候选帖 = 近 watch_days 品牌帖优先 + 活跃帖；Comment ID 去重；单帖失败不阻塞；多 subreddit 间 120s 缓冲）
  - `analyst/mention_classifier.py`：DeepSeek 语义分类（reply_needed + P1/P2/P3/Skip + category/product/sentiment/reason/confidence）；未配置 key 时规则降级（投诉→P1、技术→P2、购买→P2、正面→P3 不回复）；禁止为曝光自动回复所有提及
  - `analyst/reply_engine.py`：统一 Brand Voice 草稿生成（1-3 句、非模板、不贬竞、不虚构、不公开索要个人信息、敏感转 DM；json_mode 返回 draft_reply）
  - `app/reply_store.py`：任务幂等创建 / 分类更新 / 草稿版本递增 / 队列 / 统计
  - `app/main.py`：`POST /api/geimori/draft-reply`（dry_run 不落库；非 dry_run 幂等落库；已有草稿直接返回不重复生成）、`GET /api/geimori/reply-queue`、`GET /api/geimori/reply-stats`
- **踩坑**：
  - SQLite `INSERT ... ON CONFLICT DO NOTHING` 后 `cur.rowcount` 可能为 0 但 lastrowid 无效 → create_task 冲突时显式 rollback 再 find_task 返回现有行
  - draft-reply 幂等：仅 create_task 幂等不够，第二次调用仍会重新生成草稿（drafts=2）→ 已有草稿且 status∈{draft_ready,pending_approval} 时直接返回 latest_draft
  - API 测试 fake LLM 需按 system prompt 区分分类/回复返回不同 JSON，否则分类拿到 draft 格式导致 reply_needed=False
- **回归用例**：
  - `tests/test_comment_watcher.py`：候选帖选择（品牌优先/忽略旧帖）、Comment ID 去重增量、reply 四表存在
  - `tests/test_mention_classifier.py`：LLM 分类、规则降级（投诉/正面/技术）、reply_needed_filter、确定性
  - `tests/test_reply_store.py`：幂等、分类更新+草稿版本、队列、统计、缺失查找
  - `tests/test_reply_api.py`：鉴权 401、dry_run 投诉、非 dry_run 幂等落库（tasks=1/drafts=1）、无回复需求、queue+stats
- **版本**：v0.2.9（Phase 1 核心闭环；Phase 2 飞书审批待续）

### RGI-014：Geimori Reply System V2.0 Phase 2 — 飞书审批闭环（状态机/并发锁/签名校验/人工发布交接）
- **需求**：需求文档模块四 7.1 审核卡片结构 + 7.2 审核工作流（见 docs/Geimori_Reddit_Reply_System_V2.0.md）
- **新增**：
  - `app/feishu_review.py`：飞书交互审核卡片构造（优先级/Subreddit/产品/原帖链接/评论原文/上下文/AI 草稿/推荐理由/状态 + Approve/Edit&Approve/Regenerate/Reject/Skip 五按钮）；`verify_callback()` HMAC-SHA256 签名 + verification token 双重校验；群机器人 webhook 推送（复用 youtube-kol-monitor 的 send_feishu_card 模式，任何异常不抛出）
  - `app/reply_store.py`：审批状态机 `apply_approval`（approve/edit_approve/reject/skip/regenerate，仅 draft_ready 可审批 → 并发冲突返回 conflict）；`effective_approval`（同一任务唯一有效审批，新动作 supersede 旧记录）；`manual_publish`（仅 approved 可发布、已发布拒绝重复、final_text 使用锁定批准文本）；`audit_log`
  - `app/main.py`：`POST /api/reddit/reply-approve`（人工/Coze 审批，reviewer_id 必填）、`POST /api/feishu/reply-callback`（事件订阅回调：签名/令牌校验，未配置 FEISHU_APP_SECRET/VERIFICATION_TOKEN 时 503 明确提示，校验失败 403，url_verification 挑战回显，卡片 action 触发审批）、`POST /api/geimori/review-push`（dry_run 不发真实卡片）、`GET /api/geimori/audit-log`、`POST /api/geimori/manual-publish`
  - `sql/schema.sql`：reply_approvals 补 reviewer_name 列、reply_drafts 补 reason 列（线上库走 `_migrate_reply_approvals_reviewer_name` / `_migrate_reply_drafts_reason` 幂等迁移）
- **踩坑**：
  - `_set_task_status` 初始传 action 名（reject/skip）不符合 status CHECK（rejected/skipped）→ 映射 target 状态
  - manual_publish 重复调用先命中 status 检查（published≠approved）而非已发布检查 → 先查 reply_publications 已有 published 记录返回 "already published"（409）
  - 飞书回调接口若用 pydantic 模型收 body，TestClient 传原始字符串 body 时 422 → 改为直接收 Request + 手动 json.loads，签名基于原始 body_raw
- **回归用例**：
  - `tests/test_reply_approval.py`：approve 正常流转+重复审批 409；edit_approve 缺文本 422/带文本锁定；reject/skip 终态；manual_publish 未审批 422/审批后发布成功/重复 409；regenerate 仅审计不改状态；audit-log；review-push dry_run（五按钮齐全+评论原文+草稿）；回调未配置 503/错误签名 403/challenge 回显/卡片 action approve+防并发 409/缺头 403
- **版本**：v0.2.10（Phase 2 飞书审批闭环；Phase 3 ChatGPT MCP/知识库待续）

### RGI-014b：Phase 2 线上部署踩坑 — API 服务启动未迁移 schema 导致 500 + 线上全链路验证
- **现象**：v0.2.10 部署成功但 `POST /api/geimori/draft-reply` 落库返回 500
- **根因**：`CREATE TABLE IF NOT EXISTS` 只建新表、不给已存在表补列；schema.sql 新增 reply_drafts.reason / reply_approvals.reviewer_name 后，线上库列缺失 → insert_draft 插入 8 列时 SQLite 报错（此前 collector 定时器跑过 init_schema，但 API 服务启动不执行）
- **修复**：`app/main.py` 增加 FastAPI lifespan，启动时 `collector.storage.init_schema()` 幂等执行 schema + 迁移（路径优先相对仓库 sql/schema.sql，回退 "sql/schema.sql"）；迁移失败不阻断启动、写接口返回明确错误
- **附带**：`test_aggregate.py` 两个时间敏感测试改用固定 now（真实 now 在整点前几分钟运行时边界前提断言偶发失败）
- **回归用例**：`test_reply_approval.py::test_startup_schema_migration_adds_columns`（旧库无新列 → init_schema 自动补列）
- **线上实测（全部通过）**：
  - draft-reply 落库 task#1 P1/product_complaint confidence 0.95 → draft_ready
  - review-push dry_run：卡片标题 "Geimori 回复审核 · P1 紧急"、五按钮齐全、含评论原文+草稿
  - reply-approve approve → approved + effective 审批 + approved_text 锁定；重复 approve → 409 "task no longer in draft_ready"
  - manual-publish → published（final_text=锁定文本）；重复发布 → 409 "already published"
  - reject → rejected；edit_approve 自定义文本 → approved + 文本锁定
  - audit-log 3 条完整；reply-stats 状态分布正确
  - feishu callback 未配置 → 503 明确提示
- **版本**：v0.2.10.1（Phase 2 完成）

### RGI-015：Geimori Watch 附原帖链接（用户需求 2026-10-28）
- **需求**：Daily Pulse 的 Geimori Watch 面板命中 Geimori 时，附上涉及 Geimori 的原帖链接（title 可点击跳 reddit.com），便于直接核对口碑来源。
- **实现**：
  - `app/aggregate.py`：新增确定性 `brand_mention_posts(posts)`（与 brand_mentions 同口径 GEIMORI_KEYWORDS 子串匹配），返回精简字段 post_id/title/subreddit/permalink/score/num_comments/created_utc（created_utc 转 isoformat 可 JSON 化）；`build_daily_context` 返回值增加 `geimori_mention_posts`。
  - `app/main.py`：analysis-batch 响应增加 `geimori_mention_posts`（context 字段透传，缺省 []）。
  - `coze/render_daily.py`：build_pulse 的 geimori_watch 增加 `posts`（取 payload.geimori_mention_posts，容错 _as_list）；Geimori Watch 面板 detail 下方渲染 `geimori-posts` 链接列表（≤10 条，permalink 非 http 前缀自动补 reddit.com 域名）；CSS 新增 .geimori-posts/.gw-sub。
- **兼容**：旧 payload 无 geimori_mention_posts 字段 → posts=[]，不渲染链接列表（无回归）。
- **回归用例**：
  - `tests/test_aggregate.py::test_brand_mention_posts`（sample_posts 只 p2 命中、字段精简、created_utc 已字符串化）、`test_brand_mention_posts_empty`（无品牌命中返回 []）
  - `tests/test_render_daily.py::test_geimori_watch_shows_mention_post_links`（pulse.posts 有值 + 渲染含 geimori-posts 与 https://www.reddit.com 链接）、`test_geimori_watch_no_posts_when_missing`（缺字段不渲染链接列表）
- **版本**：v0.3.0
- **附带修复**：`build_daily_context` 增加可注入 `now` 参数（生产缺省真实时间，仅测试用）；`test_daily_context_default_start_floors_to_hour` 传固定 now，消除跨日期漂移导致 CI 偶发失败（RGI-009/RGI-014 同族时间敏感测试）

## RGI-016（2026-11-02）：Mikuni T38 化油器帖误判 Geimori 提及
- **现象**：Reddit Daily Pulse 显示"Geimori 3 次提及"，实为 3 条 Yamaha Virago 摩托车化油器帖（正文含 Mikuni T38 化油器型号），被 `GEIMORI_KEYWORDS` 中 `"t38"` 子串匹配误判；另 1 条 base64 乱码帖撞上 "T38" 子串。
- **根因**：
  1. `keywords.has_any` 用纯子串匹配，`t38` 命中化油器型号与随机 base64；
  2. 搜索补抓 `DEFAULT_SEARCH_KEYWORDS` 含 `t38`，Reddit search 返回跨版结果（/r/motorcycles、/r/virago），`parse_post` 写死查询版名导致 subreddit 字段错标。
- **修复**：
  - `keywords.has_geimori()`：品牌词（geimori/mywirsh/wirsh）词边界匹配；机型词（gu63/gu38/gu64/t38/t38 plus/t38 battery gen2）词边界 + 化油器/摩托车机械语境词（mikuni/carburetor/virago/yamaha/motorcycle/throttle/bogging/pilot jet/main jet）命中则不算提及；
  - `aggregate`：compute_kpi / brand_mentions / brand_mention_posts 改用 has_geimori（mention_stats 支持 matcher 注入）；
  - `comment_watcher`：品牌相关优先判定改用 has_geimori；
  - `parser.parse_post`：subreddit 取帖子自身值（raw.subreddit），不写死查询版；
  - `scheduler._run_search_backfill`：搜索补抓结果按监控 subreddit 白名单过滤跨版噪声。
- **回归用例**：`tests/test_keywords.py`（5 用例）、`tests/test_aggregate.py::test_compute_kpi_mikuni_t38_not_geimori`、`test_brand_mention_posts_excludes_mikuni`。
- **验证**：11-02 报告 payload 重算：旧逻辑 4 条全为误报，修复后 geimori 提及 0 条；全量 103 passed。
- **版本**：v0.3.1

---

## RGI-017：Napier T38 汽车/自行车帖误判为 Geimori 提及（2026-11-04）

- **现象**：2026-11-04 Daily Pulse 显示"Geimori 仅被提及 1 次"，实为 1 条 r/GlobalAutoDatabase 自动发布的汽车数据库帖（标题 "Napier T38 Colonial Deluxe British Rugged Edwardian Tourer"，Napier 为英国老牌汽车/摩托车品牌），被 `has_geimori()` 机型词 `t38` 命中。
- **根因**：RGI-016 的机械语境排除词表只覆盖化油器/摩托车语境（mikuni/carburetor/yamaha/virago/motorcycle/throttle/bogging/pilot jet/main jet），Napier T38 帖不含这些词，但属于汽车/自行车/古董车语境，漏排。
- **修复**：`keywords.MECHANICAL_AMBIGUITY_TERMS` 扩充汽车/自行车语境词：napier、bicycle、bike、tourer、touring、edwardian、automobile、vehicle、motorbike、motor bike、classic car。
- **回归用例**：`tests/test_keywords.py::test_napier_t38_automobile_not_geimori`（Napier T38 不算提及；正常 T38 磨豆机帖仍算提及）。
- **验证**：全量测试 108 passed；11-04 报告 payload 重算：geimori 提及 1 → 0，今日 HTML 已修正重渲染。
- **版本**：v0.3.2

---

## RGI-018：新增 Monid 免费 Reddit API 数据源后端（2026-12-13）

- **背景**：服务器数据中心 IP 对 Reddit 公开 JSON 端点长期 403；RSS 可用但缺失 score/num_comments 热度字段。Monid（monid.ai）提供免费 Reddit 读接口（/free/reddit/*，50次/时、200次/天），返回含 score/commentCount。
- **实现**：
  - 新增 `collector/monid_fetcher.py`：`MonidRedditFetcher`，POST https://api.monid.ai/v1/run（Bearer key），实现 `fetch_new_posts`（/free/reddit/subreddit-posts，≤25帖）、`search_posts`（/free/reddit/search，≤10帖）、`fetch_comments`（/free/reddit/comments，≤25条）；`_normalize_post` 兼容字段命名（id/t3_、title/postTitle、selftext/content、score/upvotes、num_comments/commentCount、permalink/url、created_utc/createdAt）。
  - `collector/reddit_fetcher.py::build_fetcher_from_env`：配置 `REDDIT_MONID_API_KEY` 时返回 Monid 后端（fallback 现有 RSS/JSON），未配置行为不变。
  - `collector/comments.py::CommentsFetcher`：优先调用 fetcher 自带 `fetch_comments`（Monid），失败 fallback Reddit JSON/curl。
- **配置**（服务器 /opt/reddit-intel/.env）：
  - `REDDIT_MONID_API_KEY=<key>`（app.monid.ai 免费注册）
  - `REDDIT_MONID_PROVIDER=monid`（可选，provider slug 以 monid discover 实测为准）
- **回归用例**：`tests/test_monid_fetcher.py`（17 项：normalize/请求格式/401/429/成功/fallback/env 切换）。
- **验证**：全量测试 123 passed。
- **版本**：v0.4.0

### RGI-018 修复记录（2026-12-13 实弹验证）

- **v0.4.1（provider+嵌套 input）**：Monid discover 实测正确 provider 为 `sft`（Simple Free Tools，非 `monid`）；`DEFAULT_PROVIDER="sft"`、`build_fetcher_from_env` 兜底 `"sft"`；`/v1/run` 的 input 必须嵌套 `{"body":{...},"queryParams":{},"pathParams":{}}`（平铺被忽略返回空）；响应在 `output.posts`，字段为 `likes`/`postedAt`/`author`(dict{handle})/`text`/`url`；移除不支持的 `after` 分页（sft schema `additionalProperties:false`）；GitHub Secret `REDDIT_MONID_API_KEY` 创建 + deploy.yml .env 模板补两行（防部署抹 key）。
- **v0.4.2（created_utc NOT NULL 修复）**：Monid `postedAt` 为 ISO 字符串（如 `2026-12-13T07:05:24.000Z`），scheduler 下游 `parse_post._epoch_to_utc` 只认 epoch 秒，透传导致 `created_utc=None` → `sqlite3.IntegrityError: NOT NULL constraint failed: reddit_posts.created_utc`。`_normalize_post` 新增 `_iso_to_epoch` 统一转 epoch 秒（与 Reddit JSON 同构），补端到端回归测试。
- **v0.4.3（search/comments 参数对齐 + 评论归一化）**：sft `/free/reddit/search` 只接受 `query/limit/postedWithin`（传 `q/subreddit/sort` 会 400），且为全局搜索（跨版结果由 scheduler `monitored_subreddits` 白名单过滤）；`/free/reddit/comments` 只接受 `post`(URL 或 id)/`limit`（传 `post_id` 会 400），返回 `id/author/text/likes/replies/postedAt/parentId/depth`，新增 `_normalize_comment` 映射为 `reddit_comments` 行；`CommentsFetcher` curl fallback 增加 `_curl_get_text` 存在性保护（Monid fetcher 无此方法，否则 AttributeError）。
- **验证**：v0.4.3 CI 完整验证通过——Monid fetched 10 posts(r/pourover) + 10 posts(r/espresso)、comments 29 条入库、`Total new posts inserted: 11`、reddit_posts 5019/reddit_comments 29、analysis-batch batch_id=78 返回 21 帖；本地 131/131 测试通过。
