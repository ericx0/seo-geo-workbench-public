"""离线核对源码和禁止提交的文件。"""
from pathlib import Path
import subprocess
import sys
import re
paths = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")[:-1]
errors = []
for path in paths:
    p = Path(path)
    if (p.name.startswith(".env") and p.name != ".env.example" or p.suffix.lower() in
        {".sqlite", ".sqlite3", ".db", ".key", ".pem", ".log", ".xlsx", ".csv", ".pfx", ".zip"}
        or p.name in {"state.json", "launch-approval.json", "rfq-config.php", "sites.registry.json"}
        or set(p.parts) & {"node_modules", "__pycache__", ".venv", "05_logs", "uploads", "backups"}
        or path.startswith("src/content/cases/") and p.name != "placeholder-patient-journey.md"):
        errors.append(path)
    if p.suffix == ".py":
        compile(p.read_bytes(), path, "exec")
    if p.suffix in {".mjs", ".js", ".cjs"}:
        subprocess.run(["node", "--check", path], check=True)
    if p.suffix.lower() in {".py", ".js", ".ts", ".tsx", ".mjs", ".astro", ".ps1", ".php", ".json", ".yaml", ".yml", ".md", ".txt"}:
        text = p.read_text(encoding="utf-8-sig")
        if re.search(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{30,}|AKIA[A-Z0-9]{16}|https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-f0-9-]{32,}", text):
            errors.append(path)
if errors:
    sys.exit("检查未通过，请核对文件：" + ", ".join(errors))
print("检查通过，文件数", len(paths))
