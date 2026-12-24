#!/usr/bin/env python3
"""构建分子点群实验室的分发物料。

输入：config/distribution.json（集中配置：Clarity 项目 ID、GitHub Pages 仓库信息、短链渠道清单）
输出：
  1. 短链（按渠道批量生成，回写到配置的 shortUrl 字段）
  2. 与短链一一对应的二维码 PNG + SVG（assets/qr/<channel-id>.png|svg）
  3. 短链分发页面 shortlinks.html（短链、目标地址、二维码下载入口）
  4. GitHub Pages 镜像目录 site/（index.html、shortlinks.html、assets/qr、README.md、.nojekyll）

用法：
  python scripts/build_distribution.py                  # 完整构建（缺短链时联网生成）
  python scripts/build_distribution.py --offline        # 不联网生成短链（GitHub Actions 用）
  python scripts/build_distribution.py --source workbuddy  # 从已发布的 WorkBuddy 页面抓取主页面
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "distribution.json"
TEMPLATE = ROOT / "scripts" / "templates" / "shortlinks.html"
CLARITY_PLACEHOLDER = "__CLARITY_PROJECT_ID__"
CLARITY_ID_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
TZ_CN = timezone(timedelta(hours=8))


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def log(tag: str, msg: str) -> None:
    print(f"[{tag:<8}] {msg}")


def rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT))
    except ValueError:
        return str(p)


def http_get(url: str, timeout: int = 25, retries: int = 3) -> str:
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "point-group-lab-distribution/1.0 (+https://github.com/neolxf)",
                    "Accept": "text/html,application/json,text/plain,*/*",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise last  # type: ignore[misc]


def http_post_form(url: str, data: dict, timeout: int = 25) -> str:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "User-Agent": "point-group-lab-distribution/1.0 (+https://github.com/neolxf)",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


# --------------------------------------------------------------------------
# 短链服务（免账号、免密钥；失败自动降级到下一个）
# --------------------------------------------------------------------------
def shorten_vgd(target: str) -> str:
    raw = http_get("https://v.gd/create.php?format=json&url=" + urllib.parse.quote(target, safe=""))
    data = json.loads(raw)
    if "shorturl" not in data:
        raise RuntimeError(data.get("error", raw[:120]))
    return data["shorturl"]


def shorten_spoo(target: str) -> str:
    raw = http_post_form("https://spoo.me/", {"url": target})
    data = json.loads(raw)
    if "short_url" not in data:
        raise RuntimeError(raw[:120])
    return data["short_url"].replace("http://", "https://", 1)


def shorten_dagd(target: str) -> str:
    raw = http_post_form("https://da.gd/shorten", {"url": target}).strip()
    if not raw.startswith("http"):
        raise RuntimeError(raw[:120])
    return raw


PROVIDERS = {"vgd": shorten_vgd, "spoo": shorten_spoo, "dagd": shorten_dagd}


def channel_target(cfg: dict, ch: dict) -> str:
    """渠道专属目标地址：在基础地址上附加 ?ch=<channel-id>。

    短链服务（如 v.gd）会对相同目标去重，附加渠道参数后每个渠道才有独立短链，
    二维码才能与短链一一对应；该参数不影响分享页解析（nodeId 取自路径）。
    """
    base = ch.get("target") or cfg["site"]["canonicalUrl"]
    param = cfg["shortLinks"].get("channelParam", "ch")
    if not param:
        return base
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{param}={urllib.parse.quote(ch['id'])}"


def resolve_short_links(cfg: dict, offline: bool, config_path: Path) -> None:
    sl = cfg["shortLinks"]
    chain = [sl.get("provider", "vgd")] + [p for p in sl.get("fallbacks", []) if p]
    changed = False

    for ch in sl["channels"]:
        if ch.get("shortUrl"):
            log("short", f"{ch['id']:<18} 复用 {ch['shortUrl']}")
            continue
        if offline:
            raise SystemExit(f"[short] 渠道 {ch['id']} 缺少 shortUrl，且当前为 --offline 模式")

        target = channel_target(cfg, ch)
        errors = []
        for name in chain:
            fn = PROVIDERS.get(name)
            if not fn:
                errors.append(f"{name}: 未知 provider")
                continue
            try:
                url = fn(target)
                ch["shortUrl"] = url
                changed = True
                log("short", f"{ch['id']:<18} {url}  ({name} → {target})")
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                log("short", f"{ch['id']:<18} {name} 失败：{exc}")
        else:
            raise SystemExit(f"[short] 渠道 {ch['id']} 生成失败：{' | '.join(errors)}")

    if changed:
        save_config(cfg, config_path)


def save_config(cfg: dict, config_path: Path) -> None:
    config_path.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    log("config", f"已回写短链到 {config_path}")


# --------------------------------------------------------------------------
# 二维码：每个短链一张 PNG + 一张 SVG
# --------------------------------------------------------------------------
def hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    return tuple(int(v[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def make_qr(url: str, png_path: Path, svg_path: Path, qr_cfg: dict) -> None:
    import qrcode

    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=int(qr_cfg.get("boxSize", 12)),
        border=int(qr_cfg.get("border", 2)),
    )
    qr.add_data(url)
    qr.make(fit=True)

    fill = qr_cfg.get("fill", "#111827")
    back = qr_cfg.get("back", "#ffffff")
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img = qr.make_image(fill_color=hex_to_rgb(fill), back_color=hex_to_rgb(back))
    img.save(png_path, format="PNG", optimize=True)

    matrix = qr.get_matrix()
    n = len(matrix)
    path_cmds = []
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if row[x]:
                x0 = x
                while x < n and row[x]:
                    x += 1
                path_cmds.append(f"M{x0} {y}h{x - x0}v1h-{x - x0}z")
            else:
                x += 1
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR code">'
        f'<rect width="{n}" height="{n}" fill="{back}"/>'
        f'<path d="{"".join(path_cmds)}" fill="{fill}"/></svg>\n'
    )
    svg_path.write_text(svg, encoding="utf-8", newline="\n")


def build_qr_codes(cfg: dict) -> list[dict]:
    qr_cfg = cfg["shortLinks"].get("qr", {})
    qr_dir = ROOT / qr_cfg.get("dir", "assets/qr")
    if qr_dir.exists():
        for old in qr_dir.iterdir():
            if old.suffix.lower() in (".png", ".svg"):
                old.unlink()

    rows = []
    for ch in cfg["shortLinks"]["channels"]:
        target = channel_target(cfg, ch)
        short = ch.get("shortUrl") or target
        png_path = qr_dir / f"{ch['id']}.png"
        svg_path = qr_dir / f"{ch['id']}.svg"
        make_qr(short, png_path, svg_path, qr_cfg)
        rows.append(
            {
                "id": ch["id"],
                "label": ch["label"],
                "note": ch.get("note", ""),
                "target": target,
                "shortUrl": short,
                "png": png_path,
                "svg": svg_path,
            }
        )
        log("qr", f"{ch['id']:<18} {png_path.relative_to(ROOT)} ({png_path.stat().st_size} B)")
    return rows


# --------------------------------------------------------------------------
# 短链分发页面
# --------------------------------------------------------------------------
def render_shortlinks(cfg: dict, rows: list[dict], out_path: Path, home_href: str) -> None:
    provider = cfg["shortLinks"].get("provider", "vgd")
    mirror = cfg["githubPages"]["baseUrl"]
    cards = []
    for r in rows:
        b64 = base64.b64encode(r["png"].read_bytes()).decode("ascii")
        label = html.escape(r["label"])
        note = html.escape(r["note"])
        short = html.escape(r["shortUrl"], quote=True)
        target = html.escape(r["target"], quote=True)
        cards.append(
            f"""    <article class="card" data-channel="{html.escape(r['id'], quote=True)}">
      <div class="card-top">
        <div>
          <h3>{label}</h3>
          <p class="note">{note}</p>
        </div>
        <span class="tag">短链</span>
      </div>
      <div class="qr-box">
        <img class="qr" src="assets/qr/{r['id']}.svg" alt="{label} 二维码" width="200" height="200" loading="lazy">
      </div>
      <dl class="meta">
        <div class="row">
          <dt>短链</dt>
          <dd>
            <a class="url short" href="{short}" target="_blank" rel="noopener">{short}</a>
            <button type="button" class="btn copy" data-copy="{short}" aria-label="复制短链">复制</button>
          </dd>
        </div>
        <div class="row">
          <dt>目标</dt>
          <dd><a class="url target" href="{target}" target="_blank" rel="noopener">{target}</a></dd>
        </div>
      </dl>
      <div class="actions">
        <a class="btn primary" href="data:image/png;base64,{b64}" download="{r['id']}.png">下载二维码 PNG</a>
      </div>
    </article>"""
        )

    tpl = TEMPLATE.read_text(encoding="utf-8")
    replacements = {
        "{{TITLE}}": html.escape(cfg["site"]["title"]),
        "{{HOME_HREF}}": html.escape(home_href, quote=True),
        "{{CANONICAL_URL}}": html.escape(cfg["site"]["canonicalUrl"]),
        "{{MIRROR_URL}}": html.escape(mirror),
        "{{GENERATED_AT}}": datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M"),
        "{{PROVIDER}}": html.escape(provider),
        "{{CHANNEL_COUNT}}": str(len(rows)),
        "{{CARDS}}": "\n".join(cards),
    }
    page = tpl
    for k, v in replacements.items():
        page = page.replace(k, v)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8", newline="\n")
    log("page", f"{rel(out_path)} ({out_path.stat().st_size} B, {len(rows)} 个渠道)")


# --------------------------------------------------------------------------
# 主页面来源 & Clarity 注入
# --------------------------------------------------------------------------
PAGE_INJECT_SCRIPT_RE = re.compile(
    r"<script\b[^>]*\bsrc=\"/page/page_comm/inject\.js\"[^>]*>\s*</script>[ \t]*\r?\n?", re.I
)
PAGE_NODE_ATTR_RE = re.compile(r'\s+data-(?:page-node-id|pnid-children)="[^"]*"')
PAGE_PNID_COMMENT_RE = re.compile(r"<!--pnid:[0-9A-Za-z_-]+-->")


def strip_publisher_artifacts(page: str) -> str:
    """剥掉资料库发布器注进静态页的痕迹，镜像到 GitHub Pages 时保持干净。

    发布器会往每个标签塞 `data-page-node-id` / `data-pnid-children` 属性、
    `<!--pnid:...-->` 注释，并插入 `<script src="/page/page_comm/inject.js">`。
    这些在外部域名下只会让 inject.js 404，且让正文多出约 8 KB 噪声。
    """
    out = PAGE_INJECT_SCRIPT_RE.sub("", page)
    out = PAGE_NODE_ATTR_RE.sub("", out)
    out = PAGE_PNID_COMMENT_RE.sub("", out)
    return out


def fetch_published_source(cfg: dict) -> str:
    share_url = cfg["site"]["canonicalUrl"]
    log("source", f"抓取已发布页面：{share_url}")
    shell = http_get(share_url)
    m = re.search(r"__PUBLISH_BOOTSTRAP__\s*=\s*(\{.*?\});", shell, re.S)
    if not m:
        raise SystemExit("[source] 分享页里没有找到 __PUBLISH_BOOTSTRAP__")
    boot = json.loads(m.group(1))
    base = boot["artifact"]["url"]
    if not base.endswith("/"):
        base += "/"
    main_page = cfg["site"]["mainPage"]
    log("source", f"发布目录：{base}")
    raw = http_get(base + main_page)
    clean = strip_publisher_artifacts(raw).replace("\r\n", "\n").replace("\r", "\n")
    if clean != raw:
        log("source", f"已剥离发布器注入物并统一 LF（{len(raw)} → {len(clean)} 字符）")
    return clean


def load_source_html(cfg: dict, source: str) -> str:
    local = ROOT / cfg["site"]["mainPage"]
    if source == "workbuddy":
        return fetch_published_source(cfg)
    if source == "local":
        return local.read_text(encoding="utf-8")
    # auto
    if local.exists():
        return local.read_text(encoding="utf-8")
    return fetch_published_source(cfg)


def inject_clarity(page: str, cfg: dict) -> str:
    c = cfg.get("clarity", {})
    pid = (c.get("projectId") or "").strip()
    if not c.get("enabled", True) or not pid:
        log("clarity", "未配置 projectId（或已禁用）—— 页面中的统计块保持惰性占位，不会加载脚本")
        return page
    if not CLARITY_ID_RE.match(pid):
        log("clarity", f"projectId 格式异常（应为 6–32 位字母数字），已忽略：{pid!r}")
        return page
    if CLARITY_PLACEHOLDER not in page:
        log("clarity", "页面里没有找到 Clarity 占位符，跳过注入")
        return page
    out = page.replace(CLARITY_PLACEHOLDER, pid)
    log("clarity", f"已注入 Clarity Project ID：{pid[:4]}…（pageTag={c.get('pageTag', '')}）")
    return out


# --------------------------------------------------------------------------
# GitHub Pages 镜像目录
# --------------------------------------------------------------------------
README_TPL = """# 分子点群实验室 · Point Group Lab

《结构化学》第四章「分子的对称性」配套的 3D 交互教学页：27 个点群 / 71 个分子，几何自证推导对称元素，点击任一元素可播放真实对称操作。

## 在线入口

| 入口 | 地址 |
|---|---|
| 教学页（GitHub Pages 镜像） | {mirror} |
| 短链分发中心（二维码下载） | {mirror}shortlinks.html |
| 主发布链接（WorkBuddy） | {canonical} |

## 目录

- `index.html` —— 教学页（由 `point-group-lab.html` 构建生成，已注入 Clarity 统计）
- `shortlinks.html` —— 短链分发页：短链、目标地址、二维码下载
- `assets/qr/` —— 各渠道二维码（`<channel-id>.png` 与 `<channel-id>.svg`）
- `config/distribution.json` —— 集中配置：Clarity 项目 ID、GitHub Pages 仓库信息、短链渠道清单
- `scripts/build_distribution.py` —— 构建脚本
- `.github/workflows/mirror.yml` —— 自动镜像工作流（push / 每日定时 / 手动触发）

## 更新方式

1. 修改 `config/distribution.json`（新增渠道、更换 Clarity 项目 ID 等）。
2. 本地运行 `python scripts/build_distribution.py`：生成短链、二维码、`shortlinks.html` 与 `site/`。
3. 推送 `config/` 与 `scripts/` 后，GitHub Actions 会自动从主发布链接抓取最新教学页并同步到 Pages。

页面仅采集匿名点击 / 滚动热力图（Microsoft Clarity），不收集姓名、学号等个人信息。
"""


def build_site(cfg: dict, rows: list[dict], source_html: str, site_dir: Path) -> None:
    site_dir = site_dir.resolve()
    if site_dir == ROOT.resolve() or site_dir.parent == site_dir:
        raise SystemExit("[site] 拒绝把站点输出到项目根目录或盘符根目录")
    if site_dir.exists():
        shutil.rmtree(site_dir)
    (site_dir / "assets" / "qr").mkdir(parents=True, exist_ok=True)

    # 1) 教学页：注入 Clarity 后写入 index.html
    index_html = inject_clarity(source_html, cfg)
    (site_dir / "index.html").write_text(index_html, encoding="utf-8", newline="\n")
    log("site", f"index.html ({len(index_html.encode('utf-8'))} B)")

    # 2) 短链分发页（相对路径与站点结构一致）
    render_shortlinks(cfg, rows, site_dir / "shortlinks.html", home_href="index.html")

    # 3) 静态资源：二维码 PNG + SVG 原样镜像
    qr_dir = ROOT / cfg["shortLinks"].get("qr", {}).get("dir", "assets/qr")
    for f in sorted(qr_dir.iterdir()):
        if f.suffix.lower() in (".png", ".svg"):
            shutil.copy2(f, site_dir / "assets" / "qr" / f.name)
    log("site", f"assets/qr/ 已镜像 {len(list((site_dir / 'assets' / 'qr').iterdir()))} 个文件")

    # 4) 其他
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")
    (site_dir / "README.md").write_text(
        README_TPL.format(
            mirror=cfg["githubPages"]["baseUrl"],
            canonical=cfg["site"]["canonicalUrl"],
        ),
        encoding="utf-8",
        newline="\n",
    )
    # 5) 仓库自带的配置 / 构建脚本 / 自动镜像工作流（供 GitHub Actions 使用）
    (site_dir / "config").mkdir(parents=True, exist_ok=True)
    (site_dir / "config" / "distribution.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (site_dir / "scripts" / "templates").mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__).resolve(), site_dir / "scripts" / "build_distribution.py")
    shutil.copy2(TEMPLATE, site_dir / "scripts" / "templates" / "shortlinks.html")
    wf = ROOT / "scripts" / "templates" / "mirror.yml"
    if wf.exists():
        (site_dir / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        shutil.copy2(wf, site_dir / ".github" / "workflows" / "mirror.yml")
    log("site", "已写入 config/、scripts/、.github/workflows/（GitHub Actions 自动镜像）")
    log("site", f"镜像目录：{site_dir}")


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="构建短链、二维码、分发页与 GitHub Pages 镜像")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    ap.add_argument("--offline", action="store_true", help="不联网生成短链（必须已有 shortUrl）")
    ap.add_argument(
        "--source",
        choices=["auto", "local", "workbuddy"],
        default="auto",
        help="主页面来源：auto=本地优先，local=仅本地，workbuddy=从已发布链接抓取",
    )
    ap.add_argument("--site-dir", default="", help="镜像输出目录（默认取配置 githubPages.siteDir）")
    args = ap.parse_args()

    config_path = Path(args.config).resolve()
    cfg = json.loads(config_path.read_text(encoding="utf-8"))

    log("config", f"{config_path}")
    resolve_short_links(cfg, args.offline, config_path)
    rows = build_qr_codes(cfg)
    render_shortlinks(cfg, rows, ROOT / "shortlinks.html", home_href="point-group-lab.html")

    source_html = load_source_html(cfg, args.source)
    site_dir = Path(args.site_dir).resolve() if args.site_dir else ROOT / cfg["githubPages"].get("siteDir", "site")
    build_site(cfg, rows, source_html, site_dir)

    print()
    print("短链清单")
    print("-" * 78)
    for r in rows:
        print(f"  {r['id']:<18} {r['shortUrl']:<28} -> {r['target']}")
    print("-" * 78)
    print(f"完成：{len(rows)} 个渠道，二维码在 {cfg['shortLinks'].get('qr', {}).get('dir', 'assets/qr')}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
