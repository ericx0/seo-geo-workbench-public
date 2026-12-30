#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AutoSEO daily Feishu report (zero paid API calls; reads local Postgres + Feishu bot API)."""
import argparse
import hashlib
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = Path(os.environ.get("FEISHU_ENV_PATH", str(REPO_ROOT / ".env")))
CONTROL_DB = Path(os.environ.get("FEISHU_CONTROL_DB", str(REPO_ROOT / "local-agent/control.sqlite")))
LOG_DIR = Path(os.environ.get("AUTOSEO_LOG_DIR", str(REPO_ROOT / "reports/logs")))
LOG_PATH = LOG_DIR / "autoseo-feishu-daily.log"
PROJECT_ID = os.environ.get("AUTOSEO_PROJECT_ID", "") or (
    (REPO_ROOT / "local-agent/project-id.local").read_text(encoding="utf-8").strip()
    if (REPO_ROOT / "local-agent/project-id.local").is_file() else ""
)
PG_CONTAINER = os.environ.get("AUTOSEO_PG_CONTAINER", "seo-pilot-postgres-1")
LARK_API_BASE = os.environ.get("LARK_API_BASE", os.environ.get("FEISHU_API_BASE", "https://open.feishu.cn")).rstrip("/")


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def read_env(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        ok = k.strip()
        ov = v.strip().strip('"').strip("'")
        if ok:
            out[ok] = ov
    return out


def read_group_id() -> str:
    try:
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(f"file:{CONTROL_DB}?mode=ro", uri=True)) as con:
            row = con.execute("SELECT v FROM config WHERE k = ?", ("group",)).fetchone()
        if row and row[0]:
            return str(row[0])
    except Exception as e:
        log(f"读取群绑定失败 {type(e).__name__}")
    return ""


BINDING_FILE = Path(__file__).resolve().parents[1] / "local-agent/report-binding.local"


def binding_digest(app_id: str, group: str) -> str:
    return hashlib.sha256("\n".join([app_id, PROJECT_ID, group]).encode()).hexdigest()


def approved_group(app_id: str) -> str:
    group = read_group_id().strip()
    if not app_id or not re.fullmatch(r"oc_[a-f0-9]{32}", group) or not re.fullmatch(r"prj_[A-Za-z0-9_]+", PROJECT_ID):
        return ""
    try:
        approved = BINDING_FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""
    return group if approved == binding_digest(app_id, group) else ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def open_feishu(request, timeout):
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def psql(sql: str) -> list[list[str]]:
    cmd = [
        "docker", "exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on", PG_CONTAINER,
        "psql", "-U", "autoseo", "-d", "autoseo",
        "-t", "-A", "-F", "|", "-v", "ON_ERROR_STOP=1",
    ]
    p = subprocess.run(cmd, input=sql, text=True, capture_output=True, encoding="utf-8", timeout=45)
    if p.returncode != 0:
        raise RuntimeError(f"psql failed: {p.stderr.strip()[:500]}")
    rows = []
    for line in p.stdout.splitlines():
        if line.strip() == "":
            continue
        rows.append(line.split("|"))
    return rows


def scalar(sql: str, default: str = "未知") -> str:
    try:
        rows = psql(sql)
        if rows and rows[0]:
            val = rows[0][0].strip()
            return val if val != "" else default
        return default
    except Exception as e:
        log(f"查询失败 {type(e).__name__}")
        return default


def build_report() -> str:
    if not re.fullmatch(r"prj_[A-Za-z0-9_]+", PROJECT_ID):
        raise ValueError("请配置有效的 AUTOSEO_PROJECT_ID")
    today = dt.datetime.now().strftime("%Y-%m-%d %H:%M CST")
    project = scalar(f"SELECT name || ' (' || domain || ')' FROM projects WHERE id='{PROJECT_ID}';", "Unknown Project")
    freq = scalar(f"SELECT tracking_frequency FROM projects WHERE id='{PROJECT_ID}';", "unknown")
    engines = scalar(f"SELECT array_to_string(ARRAY(SELECT jsonb_array_elements_text(engines)), ',') FROM projects WHERE id='{PROJECT_ID}';", "-")

    latest_run = psql(f"""
      SELECT status, total_tasks, done_tasks, failed_tasks, COALESCE(round(cost_usd::numeric,4)::text,'0'), (error IS NOT NULL AND error <> ''),
             COALESCE(to_char(finished_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'), to_char(created_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'))
      FROM ai_runs WHERE project_id='{PROJECT_ID}' AND NOT (status='failed' AND total_tasks=0)
      ORDER BY created_at DESC LIMIT 1;
    """)
    answers_ok = scalar(f"SELECT count(*) FROM ai_answers WHERE project_id='{PROJECT_ID}' AND status='ok';")
    answers_fail = scalar(f"SELECT count(*) FROM ai_answers WHERE project_id='{PROJECT_ID}' AND status<>'ok';")
    mentions_own = scalar(f"SELECT count(*) FROM ai_mentions WHERE project_id='{PROJECT_ID}' AND is_own=true;")
    citations = scalar(f"SELECT count(*) FROM ai_citations WHERE project_id='{PROJECT_ID}';")
    cited_own = scalar(f"SELECT count(*) FROM ai_citations c JOIN ai_sources s ON s.id=c.source_id JOIN projects p ON p.id=c.project_id WHERE c.project_id='{PROJECT_ID}' AND p.domain IS NOT NULL AND p.domain <> '' AND s.domain LIKE '%' || p.domain;")

    audit = psql(f"""
      SELECT status, COALESCE(score::text,'-'), COALESCE(pages_crawled::text,'0'), COALESCE(to_char(completed_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'),'-')
      FROM site_audits WHERE project_id='{PROJECT_ID}' ORDER BY created_at DESC LIMIT 1;
    """)
    audit_issues = scalar(f"""
      SELECT COALESCE(string_agg(severity || ':' || cnt, ', '), '-') FROM (
        SELECT severity, count(*)::text AS cnt FROM site_audit_issues
        WHERE audit_id=(SELECT id FROM site_audits WHERE project_id='{PROJECT_ID}' ORDER BY created_at DESC LIMIT 1)
        GROUP BY severity ORDER BY severity
      ) t;
    """, "-")
    crawl = psql(f"""
      SELECT status, COALESCE(score::text,'-'), COALESCE(to_char(completed_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'),'-')
      FROM crawlability_checks WHERE project_id='{PROJECT_ID}' ORDER BY created_at DESC LIMIT 1;
    """)

    trackers = psql(f"""
      SELECT c.id, c.domain, c.schedule_interval, c.devices,
             (SELECT count(*) FROM seo_rank_keywords k WHERE k.config_id=c.id)::text,
             COALESCE((SELECT status FROM seo_rank_runs r WHERE r.config_id=c.id ORDER BY r.started_at DESC LIMIT 1), '-'),
             COALESCE((SELECT count(*) FROM seo_rank_snapshots s WHERE s.run_id=(SELECT id FROM seo_rank_runs r2 WHERE r2.config_id=c.id ORDER BY r2.started_at DESC LIMIT 1))::text, '0'),
             COALESCE((SELECT count(*) FROM seo_rank_snapshots s WHERE s.run_id=(SELECT id FROM seo_rank_runs r3 WHERE r3.config_id=c.id ORDER BY r3.started_at DESC LIMIT 1) AND s.position IS NOT NULL)::text, '0')
      FROM seo_rank_configs c WHERE c.project_id='{PROJECT_ID}' AND c.is_active=true
      ORDER BY c.created_at DESC LIMIT 3;
    """)

    kw_metrics = scalar(f"SELECT count(*) FROM seo_keyword_metrics WHERE project_id='{PROJECT_ID}';")
    saved_kw = scalar(f"SELECT count(*) FROM seo_saved_keywords WHERE project_id='{PROJECT_ID}';")

    integrations = psql(f"SELECT provider, status, COALESCE(to_char(last_sync_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'),'-'), (last_error IS NOT NULL AND last_error <> '') FROM integrations WHERE project_id='{PROJECT_ID}';")
    failed_jobs = scalar(f"SELECT count(*) FROM jobs WHERE project_id='{PROJECT_ID}' AND status='failed' AND finished_at > now() - interval '24 hours';")
    online_agent = psql("SELECT name, enabled, allowed_kinds::text, COALESCE(to_char(last_seen_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI'),'-') FROM agents ORDER BY last_seen_at DESC LIMIT 1;")

    lines = []
    lines.append(f"【AutoSEO 日报】{today}")
    lines.append(f"项目：{project}")
    lines.append(f"监测频率：{freq}｜启用引擎：{engines}")
    lines.append("")
    lines.append("【AI 可见性监测（本地 Codex 代理 / 估算数据明确标注）】")
    if latest_run:
        r = latest_run[0]
        status_map = {"completed": "已完成", "partial": "部分完成", "failed": "失败", "running": "运行中", "queued": "排队中"}
        st = status_map.get(r[0], r[0])
        lines.append(f"- 最近运行：{st}（{r[2]}/{r[1]}，失败 {r[3]}，成本 ${r[4]}，{r[6]}）")
        if r[5] == "t":
            lines.append("  运行存在错误，请在本机核查")
    else:
        lines.append("- 最近运行：暂无")
    lines.append(f"- 累计 AI 回答：成功 {answers_ok} / 失败 {answers_fail}｜自身品牌提及 {mentions_own} 次｜总引用 {citations}（自身站点引用 {cited_own}）")
    lines.append("")

    lines.append("【站点审计 / 可抓取性】")
    if audit:
        a = audit[0]
        lines.append(f"- 站点审计：{a[0]}｜评分 {a[1]}｜爬取 {a[2]} 页｜问题分布 {audit_issues}（{a[3]}）")
    else:
        lines.append("- 站点审计：暂无")
    if crawl:
        c = crawl[0]
        lines.append(f"- AI 可抓取性：{c[0]}｜评分 {c[1]}/100（{c[2]}）")
    else:
        lines.append("- AI 可抓取性：暂无")
    lines.append("")

    lines.append("【关键词 / 排名监测（AI estimate 来源会显式标注）】")
    lines.append(f"- 关键词指标缓存：{kw_metrics} 条｜已保存关键词：{saved_kw} 个")
    if trackers:
        for t in trackers:
            lines.append(f"- 排名跟踪 {t[1]}｜{t[2]}/{t[3]}｜关键词 {t[4]} 个｜最近运行 {t[5]}｜快照 {t[6]} 条（前20命中 {t[7]}）")
    else:
        lines.append("- 排名跟踪器：暂无")
    lines.append("")

    lines.append("【外部数据接入（GSC / GA4 / Bing）】")
    if integrations:
        for i in integrations:
            lines.append(f"- {i[0]}：{i[1]}｜最近同步 {i[2]}" + ("｜存在错误，请在本机核查" if i[3] == "t" else ""))
    else:
        lines.append("- GSC / GA4 / Bing：尚未连接（需管理员完成 Google OAuth 授权 / 提供 Bing Webmaster API Key）")
    lines.append("")

    lines.append("【本地代理与任务健康】")
    if online_agent:
        a = online_agent[0]
        lines.append(f"- 本地代理：{a[0]}｜启用={a[1]}｜允许类型={a[2]}｜最后心跳 {a[3]}")
    else:
        lines.append("- 本地代理：未发现")
    lines.append(f"- 近 24 小时失败任务：{failed_jobs} 个")
    lines.append("")
    lines.append("注：AI 回答来自本地 Codex 代理（ChatGPT 订阅，未调用付费 API）；关键词/SERP/域名数据在未接入 DataForSEO 前为 AI 估算（已标注 source=ai），非实测数据。")
    lines.append(f"路径：http://127.0.0.1:3000/p/{PROJECT_ID}")
    return "\n".join(lines)


def get_token(app_id: str, app_secret: str) -> str:
    req = urllib.request.Request(
        f"{LARK_API_BASE}/open-apis/auth/v3/tenant_access_token/internal",
        data=json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with open_feishu(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(f"tenant token failed code={data.get('code')} msg={data.get('msg')}")
    return data["tenant_access_token"]


def send_text(token: str, chat_id: str, text: str) -> dict:
    req = urllib.request.Request(
        f"{LARK_API_BASE}/open-apis/im/v1/messages?receive_id_type=chat_id",
        data=json.dumps({"receive_id": chat_id, "msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with open_feishu(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check-binding", action="store_true", help="仅检查本机授权，不生成或发送日报")
    args = ap.parse_args()
    if args.check_binding:
        env = read_env(ENV_PATH)
        ok = bool(env.get("FEISHU_APP_SECRET") and approved_group(env.get("FEISHU_APP_ID", "").strip()))
        print("本机接收群与确认记录一致" if ok else "请重新确认绑定")
        return 0 if ok else 2
    try:
        report = build_report()
    except Exception as e:
        log(f"日报生成失败 {type(e).__name__}")
        return 1
    if args.dry_run:
        log("DRY RUN report:\n" + report)
        return 0
    env = read_env(ENV_PATH)
    app_id = env.get("FEISHU_APP_ID", "").strip()
    app_secret = env.get("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        log("missing FEISHU_APP_ID / FEISHU_APP_SECRET")
        return 2
    chat_id = approved_group(app_id)
    if not chat_id:
        log("群、应用或项目绑定尚未确认，日报未发送")
        return 2
    try:
        token = get_token(app_id, app_secret)
        if approved_group(app_id) != chat_id:
            log("发送前绑定已改变，日报未发送")
            return 2
        res = send_text(token, chat_id, report)
        code = res.get("code")
        if code == 0:
            log("日报发送成功")
            return 0
        log(f"日报发送失败，状态码 {code}")
        return 3
    except Exception as e:
        log(f"发送失败：{type(e).__name__}")
        return 4


if __name__ == "__main__":
    sys.exit(main())