# Poster Radar · 品宣海报库

一个零第三方依赖的品宣海报采集与画廊项目：按配置定时访问公开的官方活动页、发布会专题与产品页，自动筛选大尺寸品牌视觉，下载原图，按 SHA-256 去重，并在公网画廊里按品牌、类别、方向与时间筛选。

**公网访问：** https://enheng112695.github.io/poster-radar/

**源码仓库：** https://github.com/enheng112695/poster-radar

随项目附带的采集结果：**169 张海报、16 个品牌、21 个来源页面、约 60 MB**。默认覆盖飞书、钉钉、企业微信、火山引擎、阿里云、腾讯云、百度智能云、华为云、京东云、用友、金蝶、有赞、微盟、商陆花、笑铺日记、杭州衣科股份。

## 公网访问与云端更新

公网站点由 GitHub Pages 提供，不依赖你的电脑、Codex 或本地服务是否运行。任何设备打开上面的公网地址即可查看。

仓库中的 `.github/workflows/update-and-deploy.yml` 负责云端自动更新：

- 每天 `01:00 UTC`，即北京时间/上海时间 `09:00` 自动运行；也可以在 GitHub Actions 页面手动触发。
- 先运行单元测试，再执行 `python3 app.py collect` 抓取、校验、去重并重建 `public/`。
- 将更新后的来源数据、SQLite 素材库、CSV 和云画廊数据提交回仓库。
- 把 `public/` 上传为 Pages 构建产物并部署到固定公网地址。
- 公网模式下右上角按钮是「刷新数据」；本地运行 `app.py serve` 时才显示「立即采集」。

GitHub 的定时任务在高峰期可能有几分钟排队延迟。公网仓库和画廊是公开的，任何拿到链接的人都可以查看；如果要限制访问，需要另加 Cloudflare Access 等身份验证层。

## 本地运行

```bash
cd /Users/qinsi/Documents/Codex/2026-12-28/b/outputs/poster-radar
python3 app.py serve
```

浏览器会打开 `http://127.0.0.1:8765/`；如果端口被占用，会自动尝试后续端口。启动后：

- 点击右上角「立即采集」可马上再跑一轮。
- 点击「导出 CSV」导出当前筛选结果。
- 点击海报可查看原图、尺寸、来源活动、原图地址和来源页链接。

`public/index.html` 也可以直接双击打开查看静态画廊，但「立即采集」按钮在静态文件模式下只刷新页面，完整交互请使用 `app.py serve`。

## 常用命令

```bash
python3 app.py collect                    # 抓取全部来源并重建工作台数据
python3 app.py collect --source feishu-autumn-2023
python3 app.py build                      # 只从 SQLite 重建 data.json / data.js
python3 app.py status                     # 查看来源健康和素材库统计
python3 app.py export-csv                 # 导出 data/posters.csv
python3 app.py serve --port 8765          # 启动工作台
python3 app.py run                        # 采集、重建并启动工作台
python3 app.py schedule --time 09:00      # 生成 macOS LaunchAgent 配置
python3 -m unittest discover -s tests -v  # 运行单元测试
```

## 定时采集

生产环境的定时采集在 GitHub Actions：

`https://github.com/enheng112695/poster-radar/actions/workflows/update-and-deploy.yml`

计划为 `0 1 * * *`（UTC），对应每天 `09:00`（Asia/Shanghai）。任务状态和每次运行的日志都可以在 Actions 页面查看。

`schedule/com.local.poster-radar.collector.plist` 只保留为本机离线备份方案。启用命令：

```bash
cp "/Users/qinsi/Documents/Codex/2026-12-28/b/outputs/poster-radar/schedule/com.local.poster-radar.collector.plist" ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.poster-radar.collector.plist
```

日志位于 `data/collector.log`。云端工作流已经承担每日更新，一般不需要再启用本机 LaunchAgent。

## 来源配置

编辑 `sources.json` 即可增删来源。核心字段：

```json
{
  "id": "brand-campaign-2026",
  "brand": "品牌名",
  "category": "云与 AI 平台",
  "campaign": "2026 春季发布会",
  "page_url": "https://example.com/campaign",
  "priority": 80,
  "max_items": 12,
  "include_url": "cdn\\.example\\.com/.*\\.(png|jpe?g|webp)",
  "exclude_url": "favicon|qrcode|sprite",
  "prefer_url": ["主视觉|keyvisual|poster"]
}
```

- `page_url`：一个公开的官方页面；无需为每个站点写选择器。采集器会扫描 `img`、`srcset`、`data-src`、Open Graph、CSS `url(...)` 以及脚本里经过 JSON 转义的图片地址。
- `max_items`：该来源在素材库中的总容量上限；已经收录的图片不会反复占额度。
- `priority`：工作台「精选顺序」的排序权重，数值越大越靠前；同一来源内按首次发现顺序展示。
- `include_url` / `exclude_url` / `prefer_url`：可选正则，用来缩小或调整该页面的候选图片。
- `ignore_alt`：可选布尔值，忽略页面通用 `alt`，改用活动名与序号生成标题。
- `proxy_url_prefix` / `proxy_url_suffix`：可选，把候选图片改写成该站点自己公开的同源图片优化地址；仅在图片 CDN 不允许抓取而官方页面提供优化入口时使用。
- 全局默认阈值在 `defaults` 中：宽度、高度、短边、长边、宽高比、单文件大小、单页候选数和超时。

图片还会经过真实文件头识别：只接受 PNG、JPEG、WebP，排除 GIF、SVG、图标、跟踪像素、过小图片和异常比例。相同内容按 SHA-256 只保存一份；跨来源重复出现时只追加一条命中记录。

### 新增来源的建议

1. 优先选择品牌官网的发布会专题、产品活动页、案例页、新闻中心或客户故事页。
2. 用 `page_url` 指向具体活动页，而不是站内搜索、登录页或带追踪参数的临时链接。
3. 先设置较严格的 `include_url` 与 `exclude_url`，再运行 `python3 app.py collect --source <id>` 观察结果。
4. 如果页面是纯客户端渲染、需要登录、验证码或反爬验证，不要绕过；改用同一品牌的公开静态专题页。
5. 修改 `max_items` 后运行 `python3 app.py build`，库会按配置容量保留最早收录的素材。

## 工作台

- **筛选**：品牌多选、业务类别、横版/竖版/方图、近 7 天新增、全文搜索。
- **排序**：精选顺序、最新收录、最早收录、尺寸最大、按品牌。
- **视图**：瀑布流与网格；选择会记在浏览器本地。
- **详情弹窗**：大图、元数据、原图与来源页链接、复制原图地址。
- **移动端**：筛选收进侧滑抽屉，画廊双列，详情弹窗改为上下结构。
- **CSV**：按当前筛选结果导出 UTF-8 BOM 清单，方便继续用表格软件整理。

设计上不依赖 CDN 或外部字体；图标使用内联 SVG，离线也能完整显示已有素材。

## 数据与文件

```text
poster-radar/
├── .github/workflows/        # 云端定时采集与 Pages 部署
├── app.py                    # 命令行入口
├── sources.json              # 来源与阈值配置
├── radar/
│   ├── collector.py          # robots.txt、抓取、校验、容量控制、入库
│   ├── image_utils.py        # 页面提取、文件头解析、尺寸与格式判断
│   ├── store.py              # SQLite 表结构与事务
│   ├── exporter.py           # 数据集、内嵌 data.js、CSV
│   └── server.py             # 本地静态服务与 POST /api/collect
├── public/
│   ├── index.html
│   ├── styles.css
│   ├── app.js
│   ├── data.json / data.js
│   └── assets/posters/       # 下载并去重后的原图
├── data/
│   ├── posters.sqlite3       # 素材、命中、来源与运行历史
│   ├── latest_report.json
│   └── posters.csv           # export-csv 后生成
├── schedule/                 # macOS LaunchAgent 模板
└── tests/
```

每次采集会写入 `runs` 与 `source_runs`。单个来源失败只会标为 `partial`，不会清空原有素材，也不会阻塞其他来源；全部失败时命令退出码为 1，方便外部监控。

## 抓取边界

- 仅访问 `sources.json` 里列出的公开页面与图片；不登录、不提交表单、不绕过验证码或付费墙。
- 每次访问前检查对应域名的 `robots.txt`；`PosterRadar/1.0` 在 User-Agent 中明确标识；同主机请求之间至少间隔 120 ms。
- 原图版权归各品牌或原权利人所有。本项目用于内部品牌观察、活动归档与设计参考；如果要公开转载、商用投放或二次分发，请先确认授权与品牌规范。
- 品牌站点可能改版、改 CDN 地址或增加访问验证。失败原因会保留在工作台「来源状态」、`data/latest_report.json` 与 `runs` 表中，便于替换具体活动页。

## 已验证

- 单元测试：页面转义地址提取、图片头解析与尺寸过滤、候选优先级、SHA-256 去重、近 7 天统计与通用标题回退。
- 真实采集：21/21 来源成功，重复运行新增 0，素材数保持 169。
- 工作台：桌面与 390 × 844 移动视口无水平溢出；筛选、空状态、移动抽屉、详情弹窗、网格切换、CSV 下载与一键采集均已走通。
- 公网部署：GitHub Actions 运行成功；HTTPS 首页、`data.json` 与海报素材均返回 200；扩展品牌后页面显示 169 张海报、16 个品牌、21/21 来源正常。
