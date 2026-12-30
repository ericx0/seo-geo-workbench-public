# SEO & GEO Workbench（开源工具版）

一套开箱即用、**完全去私有化**的 SEO / GEO（Generative Engine Optimization）本地审计、动态评分、AutoSEO 容器编排与安全本地代理工具集。所有域名、路径、凭据和消息接收方均改为参数或环境变量配置，克隆后即可用于任意站点。

> 本仓库仅包含通用工具脚本与配置模板，不包含任何个人站点数据、密钥、报告或业务草稿。

## 功能模块

| 目录 / 文件 | 说明 |
| --- | --- |
| `auditor/full_site_audit.py` | 基于 Sitemap 的全站技术 SEO / GEO / 医疗合规爬虫（v3 支持多站 Profile、速率限制、HTTP/SOCKS5 代理、路由分组、薄内容与重复标题检测） |
| `auditor/dynamic_scorer.py` | 基于规则文件 `scoring_rules_v3.json`（兼容 v2）的纯程序化证据评分器（12 维客观分 + 合规红线） |
| `auditor/generate_report.py` | 生成交互式 HTML 审计报告（含路由模板分桶与合规红线告警）、CSV 指标表与评分 JSON |
| `auditor/cross_site_audit.py` | **双站防重复内容与品牌隔离哨兵**（对比 LinkChinaMed vs Truexmed 药品页 Title/Meta/正文 3-gram 相似度、品牌串台与分子覆盖差集） |
| `auditor/run_local_collect.py` | 调用上游 `ai-seo-auditor` 与 Crawl4AI 采集 `robots.txt`、`sitemap.xml`、`llms.txt` 及页面信号 |
| `auditor/scoring_rules_v3.json` | v3 医疗/特药垂类与合规红线评分规则（12 维权重总和 1.00；保留 `scoring_rules_v2.json` 向后兼容） |
| `sites/linkchinamed.json` / `sites/truexmed.json` | LinkChinaMed 与 Truexmed 独立站点配置文件（多语种、路由分桶、医疗 Schema 目标、权威域名与合规红线） |
| `scripts/run-dual-site-audit.sh` | Linux / macOS 双站一键巡检脚本（支持 `.env.proxy` 代理配置） |
| `deploy/linux/seo-audit.{service,timer}` | Linux `systemd` 每日定时巡检模板（适合本地 Linux 工作站 + 日本 VPN 代理常驻） |
| `autoseo/compose.pilot.yaml` | AutoSEO + PostgreSQL 本地试点 Docker Compose 配置 |
| `autoseo/.env.example` | Docker 环境变量示例 |
| `local-agent/agent.mjs` | 受控本地代理（限制接口来源与更新来源、禁止重定向） |
| `local-agent/run.ps1` | 带连续崩溃熔断与指数退避的 Windows 守护脚本 |
| `local-agent/install-safe.ps1` | 当前用户权限安全安装器（带签名校验与失败重试上限） |
| `local-agent/config.example.json` | 本地代理配置模板 |
| `scripts/autoseo-feishu-daily.py` | 可选的 AutoSEO 飞书日报脚本（只读查询本地 Postgres，含应用/项目/群联合摘要校验） |
| `tests/audit.py` / `tests/audit.mjs` | 离线回归测试（群绑定校验、代理来源与重定向拦截） |
| `audit_checks.py` | 提交范围、禁用文件、语法与私钥/令牌模式离线检查 |

## 依赖的第三方开源项目

以下上游仓库不随本仓库打包，请按需单独克隆（已被 `.gitignore` 忽略）：

- **AutoSEO**：<https://github.com/codextde/autoseo>（可克隆至 `autoseo/autoseo` 或直接使用 Docker 镜像）
- **AI SEO Auditor**：<https://github.com/ngstcf/ai-seo-auditor>（仅 `auditor/run_local_collect.py` 需要，默认路径 `auditor/ai-seo-auditor`）
- **Awesome SEO/GEO Skills**：<https://github.com/UnderleveledBuilder/awesome-seo-geo-skills>（可选，参考技能库）

## 环境要求

- Python 3.10+
- Node.js 20+（运行 `local-agent` 与 `tests/audit.mjs`）
- Docker / Docker Compose（仅运行 `autoseo/compose.pilot.yaml` 时需要）
- PowerShell（仅 Windows 守护/安装脚本需要）

## 快速开始

### 1. 安装 Python 依赖

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 全站 SEO / GEO 审计与动态报告

以你自己的域名 `https://example.com` 为例：

```bash
# 1) 全站抓取（结果默认输出到 logs/full-crawl.json）
python -B auditor/full_site_audit.py https://example.com logs/full-crawl.json

# 2) 动态计分并生成 HTML + CSV 报告（默认输出到 reports/）
python -B auditor/generate_report.py \
  logs/full-crawl.json \
  auditor/scoring_rules_v2.json \
  logs/dynamic-scored.json \
  reports/full-audit.html \
  reports/full-audit.csv
```

也可单独运行评分器：

```bash
python -B auditor/dynamic_scorer.py logs/full-crawl.json auditor/scoring_rules_v2.json logs/dynamic-scored.json
```

如需使用 `auditor/run_local_collect.py`，请先安装 `crawl4ai` 并克隆上游 `ngstcf/ai-seo-auditor` 到 `auditor/ai-seo-auditor`（或通过环境变量 `AI_SEO_AUDITOR_DIR` 指定路径）：

```bash
python -B auditor/run_local_collect.py https://example.com 1 5
```

### 3. 启动 AutoSEO（Docker Compose，可选）

```bash
cp autoseo/.env.example autoseo/.env
# 编辑 autoseo/.env，填写 DOMAIN、AUTOSEO_VERSION 和强随机 POSTGRES_PASSWORD
docker compose -f autoseo/compose.pilot.yaml --env-file autoseo/.env up -d
```

服务默认仅监听 `127.0.0.1:3000`。若容器内 DNS 无法解析目标站点，可取消注释 `compose.pilot.yaml` 中的 `extra_hosts` 示例并按需填写。

### 4. 配置本地代理（Windows PowerShell，可选）

复制模板并填入你在 AutoSEO 后台生成的安装信息：

```powershell
Copy-Item .\local-agent\config.example.json .\local-agent\config.json
# 编辑 local-agent\config.json 后使用守护脚本启动：
powershell -NoProfile -ExecutionPolicy Bypass -File .\local-agent\run.ps1
```

也可使用安全安装器注册当前用户计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\local-agent\install-safe.ps1 -HostUrl "http://127.0.0.1:3000"
```

### 5. 飞书日报脚本（可选）

`scripts/autoseo-feishu-daily.py` 默认只做只读查询，并通过以下环境变量配置，严禁把 `.env`、数据库或授权摘要提交到 Git：

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `AUTOSEO_PROJECT_ID` | AutoSEO 项目 ID（格式 `prj_...`），也可写入 `local-agent/project-id.local` | 空 |
| `AUTOSEO_PG_CONTAINER` | PostgreSQL 容器名 | `seo-pilot-postgres-1` |
| `FEISHU_ENV_PATH` | 含 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 的本机 `.env` 路径 | `<repo>/.env` |
| `FEISHU_CONTROL_DB` | 存放群绑定记录 `config(k='group', v=chat_id)` 的只读 SQLite 路径 | `<repo>/local-agent/control.sqlite` |
| `AUTOSEO_LOG_DIR` | 日报日志输出目录 | `<repo>/reports/logs` |

检查本机绑定状态（不发送消息）：

```bash
python -B scripts/autoseo-feishu-daily.py --check-binding
```

`local-agent/report-binding.local` 需由负责人核对应用、项目与群后，使用脚本内的 `binding_digest(app_id, group)` 生成 SHA-256 摘要并手动保存在本机；未绑定或摘要不匹配时会直接拒绝发送。

## 安全与自检

在提交任何改动前运行：

```bash
python -B audit_checks.py
python -B tests/audit.py
node --test tests/audit.mjs
```

PowerShell 脚本语法检查（Windows / `pwsh`）：

```powershell
foreach ($file in (Get-ChildItem -Recurse -Filter '*.ps1')) {
  $errors = $null
  [System.Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$null, [ref]$errors) | Out-Null
  if ($errors) { throw "$($file.FullName) parse failed" }
}
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。第三方上游仓库遵循各自原有协议。
