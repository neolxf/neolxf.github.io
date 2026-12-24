# 分子点群实验室 · Point Group Lab

《结构化学》第四章「分子的对称性」配套的 3D 交互教学页：27 个点群 / 71 个分子，几何自证推导对称元素，点击任一元素可播放真实对称操作。

## 在线入口

| 入口 | 地址 |
|---|---|
| 教学页（GitHub Pages 镜像） | https://neolxf.github.io/ |
| 短链分发中心（二维码下载） | https://neolxf.github.io/shortlinks.html |
| 主发布链接（WorkBuddy） | https://workbuddy.link/p/QiRZOJ6wZebOy30d31CA4Y |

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
