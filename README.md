# 个人账本 · Personal Ledger

Flask + SQLite 的本地个人财务管理系统，默认访问 http://localhost:5009。

## 功能

- **总览**：月度收支、结余、净资产、每日趋势、分类支出、账户概览。
- **银行卡管理**：银行卡 / 微信 / 支付宝账户；借记卡（I/II/III 类）、信用卡；自动或手动余额；余额校准。
- **月度限额**：每个账户可设置“每月最高使用额度”，列表展示月限额、本月已用、剩余额度与使用进度，超限高亮。
- **封面图**：每个账户可上传 1 张封面（JPG/PNG/WEBP/GIF，≤5MB），支持替换与移除。
- **卡面**：账户以 1.586 标准卡面比例呈现，无封面时按机构生成深色渐变卡面；悬停展开余额、额度进度与常用操作。
- **自定义排序**：点「排序」进入拖拽模式，拖动源元素、放入虚线空位即可。
  - 平铺视图：拖动卡片调整全局顺序。
  - 按机构分组：拖动机构标题调整机构之间的顺序（存 `group_order` 表），拖动卡片调整该机构内部的顺序；拖到本组之外松手会取消，不会把卡挪到别的机构。
  - 列表视图下进入排序会自动切到网格，退出后还原。
  - 筛选状态下排序只影响可见账户 / 可见机构，其余槽位不动。
  - 顺序存库并按之展示；`Alt + ↑ / ↓` 可键盘微调（组头聚焦时移动机构）。
- **账单**：收入/支出记录，可按月或按日筛选，可关联账户，自动模式下联动余额或信用卡欠款；可选记录心情 emoji 与「冲动消费」标记。
- **转账**：账户互转；借记卡/电子钱包向信用卡转账视为还款，不计入消费。
- **财务统计**：收支结构、资产负债、额度使用；支持按月 / 按日查看，一键调用**本地 Ollama** 生成对应月份或所选日期的财务分析报告（流式输出、复制、导出）。
- **金钱实验室**：四个偏行为观察的趣味功能——冷静室（冲动消费倒计时 + 省下钱罐 + 无支出挑战）、情绪账本（心情 × 支出 / 冲动消费 / 金钱动物人格）、平行人生（少花与复利模拟）、时间胶囊（写给未来自己的信）。
- **AI 毒舌管家**：统计页可让本地 Ollama 用毒舌但善良的方式吐槽当月账单，纯属娱乐。
- **设置与备份**：`/settings` 下载数据库+封面 zip、上传恢复（自动备份原库）、PWA 安装、API 文档入口。
- **PWA**：可安装到桌面；Service Worker 只缓存静态资源，账本页面与 API 永不缓存。
- **访问密码**：进入网站需输入密码（默认 `123456`），验证后长期保持登录；右上角「锁定网站」可立即退出并回到密码页。
- **数据本地化**：账单与报告均在本机处理，不依赖外部服务。

> 账单 CSV 导入功能已移除；`/api/export` 账单导出保留。

## 按日查看

「账单」和「财务统计」页顶部都有 **按月 / 按日** 切换。切到「按日」后选择具体日期，即可只看当天的账单、收支合计、分类结构和当日报告；「按日」偏好会记在浏览器本地。月限额始终按自然月统计，按日视图里会额外列出所选日期的消费金额。

## 金钱实验室

侧边栏「实验室」里是四个偏行为观察的趣味功能：

- **冷静室**：想买但犹豫的东西先放进来，设置 1–30 天冷静期。冷静期内可以提前忍住，到期后才能决定「还是买了」或「忍住了」。买下会自动记一笔账单并联动账户；忍住会进入省下钱罐，记录本月/累计省下金额和连续忍住次数。下方还有自动统计的「无支出挑战」。
- **情绪账本**：记账时可选一个心情 emoji，并可勾选「这是一笔冲动消费」。实验室里会按月份展示心情消费排行、冲动消费占比、情绪日历和一句对比洞察；不记录心情也完全不影响原有记账。顶部还会根据消费结构生成「金钱动物」人格。
- **平行人生**：选择全部支出或某个分类，拖动「少花比例 / 年化收益率 / 模拟年数」，实时看到每月省下、N 年后本金与收益，并用 Canvas 画出按年堆叠图。只是趣味模拟，不构成投资建议。
- **时间胶囊**：写一封给未来自己的信，设定打开日期和目标金额；到期后打开，会对比现在的净资产、期间总支出和目标完成情况。
- **历史上的今天**：总览页随机翻一笔旧账单，优先同月同日的往年记录，看看当时的自己在花什么钱。

## 设置、备份与 PWA

- 右上角 ⚙ 设置页：下载 `ledger.db` + 封面的备份 zip；上传 zip 恢复数据（需要再次输入访问密码，恢复前自动备份当前数据库）。
- PWA：在 Chrome/Edge 中打开 localhost 后可通过设置页安装到桌面；Service Worker 只缓存 CSS/JS/图标和离线页，不缓存账本页面或 API。
- API 文档：`/api-docs` 或仓库内 [docs/API.md](docs/API.md)。
- CI：`.github/workflows/tests.yml` 在 push / PR 时运行全部 unittest。

## 访问密码

进入任何页面或接口前都需要输入访问密码，默认 **`123456`**。验证成功后登录状态会保持（长期有效并随访问自动续期），重启容器也不会丢失；点击右上角 **「锁定网站」** 会立即轮换服务端锁令牌并清除本机登录状态，所有已登录浏览器都会失效，按浏览器「后退」也无法看到缓存的账本页面。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_PASSWORD` | `123456` | 网站访问密码 |
| `SECRET_KEY` | 自动生成 | 会话签名密钥；未配置时保存到 `data/.secret_key` |

修改密码：在 `.env` 中设置 `APP_PASSWORD=你的密码`，然后执行 `docker compose up -d --force-recreate`（`docker restart` 不会更新环境变量）。

登录令牌保存在 `data/.auth_token`，会话密钥保存在 `data/.secret_key`；删除 `data/.auth_token` 等同于强制所有设备重新输入密码。

> 这是单用户本地账本，密码只用于防止他人随手打开网站，不是完整的账号体系；请勿把 5009 端口直接暴露到公网。

## 启动

### Docker（推荐）

```bat
docker compose up -d --build
```

浏览器打开 http://localhost:5009 。

### 本地 Python

```bat
pip install -r requirements.txt
python app.py
```

## 本地 Ollama 财务报告

## 本地 Ollama 财务报告

默认模型 `qwen2.5:3b`（权重 1.9GB，运行占用约 2.5GB 内存），普通笔记本即可离线运行。

```bat
ollama serve
ollama list                       :: 先看本机已有哪些模型
ollama pull qwen2.5:3b           :: 若尚未下载
```

**模型如何选**：

| 模型 | 体积 | 内存占用 | 出报告速度 | 适合场景 |
| --- | --- | --- | --- | --- |
| `qwen2.5:3b` | 1.9GB | 约 2.5GB | 15 秒左右 | 默认推荐，8GB 内存以上都能跑 |
| `qwen2.5:7b` | 4.7GB | 约 5.5GB | 40 秒左右 | 内存 16GB 以上，分析更细 |
| `lfm3-omni` | 2.0GB | 约 3GB | 7 秒 | 速度最快但中文输出偏短，不推荐写报告 |

报告质量取决于模型规模。3B 模型优点是快、内存小，缺点是分析深度有限，偶尔表述空泛；
若更看重内容质量，换 `qwen2.5:7b` 后把 `OLLAMA_MODEL` 改掉即可，无需改代码。

环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | docker: `http://host.docker.internal:11434`；本地: `http://127.0.0.1:11434` | Ollama 服务地址 |
| `OLLAMA_MODEL` | `qwen2.5:3b` | 使用的模型名称 |
| `OLLAMA_TIMEOUT` | `180` | 生成超时（秒） |

### Docker 部署注意

容器内的 `127.0.0.1` 指向容器自身，访问不到宿主 Ollama，`docker-compose.yml` 已把默认地址设为
`http://host.docker.internal:11434`，并加了 `extra_hosts`。

**修改过 `docker-compose.yml` 的环境变量后，必须重建容器才会生效**（`docker restart` 不够）：

```bat
docker compose up -d --force-recreate
docker exec personal-ledger env | findstr OLLAMA
```

最后一条应能看到 `OLLAMA_BASE_URL` 与 `OLLAMA_MODEL`。也可在“统计”页看报告区上方的模型状态，
显示“本地模型 qwen2.5:3b”即为已连通；显示“本地 Ollama 未连接”则按上面的地址排查。

Windows 下如仍无法连接，确认 Ollama 监听所有网卡（`OLLAMA_HOST=0.0.0.0`）后重启 Ollama，
并允许防火墙放行 11434 端口。报告在“统计”页点击“生成财务报告”即可，流式输出，可复制或导出 `.md`。

## 数据与升级

- 数据库：`data/ledger.db`；上传的封面图：`static/uploads/covers/`。
- **真实账本数据只保留在本机，不会提交或推送到 GitHub**：`data/`、`*.db`、`.secret_key`、`.auth_token` 均在 `.gitignore` 中；`save-version.bat` 也会在提交前强制把 `data/ledger.db` 从暂存区移除。需要备份/迁移数据请用设置页的「下载备份 zip」。
- 首次启动会自动补齐新字段（`channel`、`channel_account`、`monthly_limit`、`cover_image`、`mood`、`impulse` 等）和新表（`cooling_items`、`time_capsules`、`spending_challenges`），不会清空旧账单。
- 迁移旧数据时请先停止旧容器，备份并复制原 `data/ledger.db` 到本项目 `data/`。
- 账户说明：微信 / 支付宝按“电子钱包”处理，计入借记类资产，可参与转账与账单关联。

## 版本保存与 GitHub 推送

双击 `save-version.bat`：

1. 输入版本号（例如 `v2.1`）；
2. 自动 `git add -A`、提交、打 annotated tag；
3. 把 `main` 分支和该版本 tag 推送到 `https://github.com/Strhao123/bank.git`。

首次推送需要登录 GitHub（浏览器授权或 Personal Access Token）。如果本机使用 Clash 等本地代理，脚本会检测 `127.0.0.1:12000` 并自动设置 `HTTPS_PROXY`；代理端口不同可先设置环境变量 `GIT_PROXY`，例如：

```bat
set GIT_PROXY=http://127.0.0.1:7890
save-version.bat
```

本地仓库已配置 `origin` 指向上述 GitHub 地址。`rollback.bat` 仍只做本地版本回滚，不涉及远程仓库。

## 测试

```bat
python -m unittest discover -s tests -v
```

覆盖：新增账户启用/停用状态、月限额与本月用量、渠道字段兼容、封面图上传与删除、卡片排序与机构排序接口、账单 / 统计 / 导出按日筛选、按日报告 Prompt、访问密码与锁定、金钱实验室（心情/冲动、冷静室决策与余额联动、平行人生聚合、时间胶囊、无支出挑战、金钱动物、盲盒）、AI 管家 Prompt、备份恢复与 PWA 路由、导入接口已移除。

## 目录

```
app.py                  Flask 路由、SQLite 迁移、Ollama 流式代理
templates/              Jinja2 页面（含 lab.html 金钱实验室、settings.html）
static/css/             视觉规范与页面组件（含 lab.css / settings.css）
static/js/              页面逻辑（accounts.js / modules.js / transactions.js / lab.js / settings.js）
static/sw.js            Service Worker（只缓存静态资源）
static/icons/           PWA 图标
docs/API.md             接口文档（也可访问 /api-docs）
.github/workflows/      GitHub Actions 测试
static/uploads/covers/  账户封面图（运行时生成）
tests/                  接口回归测试
data/ledger.db          SQLite 数据库
```
