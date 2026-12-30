#!/usr/bin/env python3
"""
Dual-Site SEO/GEO/Compliance Lark Interactive Card Dispatcher
- Reads latest LinkChinaMed & Truexmed scored JSONs + cross-site diff JSON.
- Sends a clean Chinese interactive card to Lark (open.larksuite.com or open.feishu.cn)
  via App Bot API (open_id / chat_id). Respects HTTP_PROXY/HTTPS_PROXY.
"""

import argparse
import json
import os
import sys
from pathlib import Path
import requests


def load_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_card(lcm: dict | None, tx: dict | None, diff: dict | None) -> dict:
    lcm_sc = f"**{lcm['objective_technical_score']} / 100**" if lcm else "未采集"
    tx_sc = f"**{tx['objective_technical_score']} / 100**" if tx else "未采集"
    lcm_comp = len((lcm or {}).get("sitewide_failures", {}).get("compliance_violations", []))
    tx_comp = len((tx or {}).get("sitewide_failures", {}).get("compliance_violations", []))
    total_comp = lcm_comp + tx_comp

    diff_status = (diff or {}).get("overall_status", "N/A")
    sim = (diff or {}).get("similarity_summary", {})
    cat = (diff or {}).get("catalog_diff", {})
    avg_sim = round(sim.get("avg_body_shingle_similarity", 0.0) * 100, 1)
    crit_dup = sim.get("critical_collisions", 0)
    only_tx = len(cat.get("only_in_site_b", []))

    header_template = "red" if (total_comp > 0 or diff_status == "FAIL") else "green"
    lcm_cov = f"{lcm['coverage']['pages_fetched_ok']}/{lcm['coverage']['sitemap_urls_discovered']}" if lcm else "-"
    tx_cov = f"{tx['coverage']['pages_fetched_ok']}/{tx['coverage']['sitemap_urls_discovered']}" if tx else "-"

    return {
        "header": {
            "title": {"tag": "plain_text", "content": "📊 LinkChinaMed & Truexmed 每日 SEO/GEO 巡检战报"},
            "template": header_template,
        },
        "elements": [
            {
                "tag": "div",
                "fields": [
                    {"is_short": True, "text": {"tag": "lark_md", "content": f"💊 **Truexmed**\n{tx_sc}（抓取 {tx_cov}）"}},
                    {"is_short": True, "text": {"tag": "lark_md", "content": f"🏥 **LinkChinaMed**\n{lcm_sc}（抓取 {lcm_cov}）"}},
                    {"is_short": True, "text": {"tag": "lark_md", "content": f"🛡️ **双站合规红线**\n**{total_comp} 处告警**（LCM:{lcm_comp} / TX:{tx_comp}）"}},
                    {"is_short": True, "text": {"tag": "lark_md", "content": f"🔀 **跨站防重哨兵**\n**{diff_status}**（均相似 {avg_sim}% · 高危 {crit_dup}）"}},
                ],
            },
            {"tag": "hr"},
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"• **药品目录差集**：Truexmed 独有分子 **{only_tx}** 个（可用于规划 LinkChinaMed 补录）\n"
                        f"• **AutoSEO 局域网后台**：http://192.168.0.106:3000\n"
                        f"• **完整 HTML 报告目录**：`aicoo-workstation:~/seo-geo-workbench-public/reports/`"
                    ),
                },
            },
            {
                "tag": "note",
                "elements": [
                    {"tag": "plain_text", "content": "由 aicoo-workstation SEO/GEO Workbench v3 自动巡检推送"}
                ],
            },
        ],
    }


def send_lark_card(api_base: str, app_id: str, app_secret: str, receive_id: str, receive_id_type: str, card: dict):
    base = api_base.rstrip("/")
    tok_resp = requests.post(
        f"{base}/open-apis/auth/v3/tenant_access_token/internal",
        json={"app_id": app_id, "app_secret": app_secret},
        timeout=15,
    )
    tok_data = tok_resp.json()
    if tok_data.get("code") != 0:
        raise RuntimeError(f"Lark token error code={tok_data.get('code')} msg={tok_data.get('msg')}")
    token = tok_data["tenant_access_token"]

    msg_resp = requests.post(
        f"{base}/open-apis/im/v1/messages",
        params={"receive_id_type": receive_id_type},
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
        json={
            "receive_id": receive_id,
            "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),
        },
        timeout=20,
    )
    msg_data = msg_resp.json()
    if msg_data.get("code") != 0:
        raise RuntimeError(f"Lark send error code={msg_data.get('code')} msg={msg_data.get('msg')}")
    return msg_data


def main() -> int:
    ap = argparse.ArgumentParser(description="Dispatch dual-site SEO/GEO summary card to Lark")
    ap.add_argument("--lcm-scored", default="logs/linkchinamed-scored.json")
    ap.add_argument("--tx-scored", default="logs/truexmed-scored.json")
    ap.add_argument("--cross-diff", default="logs/cross-site-diff-latest.json")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    lcm = load_json(Path(args.lcm_scored))
    tx = load_json(Path(args.tx_scored))
    diff = load_json(Path(args.cross_diff))
    card = build_card(lcm, tx, diff)

    if args.dry_run:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0

    app_id = os.environ.get("LARK_APP_ID", "").strip()
    app_secret = os.environ.get("LARK_APP_SECRET", "").strip()
    receive_id = os.environ.get("LARK_RECEIVE_ID", "").strip()
    receive_id_type = os.environ.get("LARK_RECEIVE_ID_TYPE", "open_id").strip()
    api_base = os.environ.get("LARK_API_BASE", "https://open.larksuite.com").strip()

    if not (app_id and app_secret and receive_id):
        print("LARK_APP_ID / LARK_APP_SECRET / LARK_RECEIVE_ID not configured; skipping Lark push.")
        return 0

    send_lark_card(api_base, app_id, app_secret, receive_id, receive_id_type, card)
    print("LARK_DUAL_SITE_CARD_SENT_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
