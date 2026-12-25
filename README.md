<p align="center">
  <img src="assets/logo.png" alt="叙影成章 Logo" width="80" />
</p>

<h1 align="center">叙影成章 · Xuying&nbsp;Studio</h1>

<p align="center">
  面向短剧编剧与编辑的 AI 大纲工作室
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/yuanshi789/xuying-studio-public" alt="MIT License" /></a>
  <a href="https://github.com/yuanshi789/xuying-studio-public/actions"><img src="https://img.shields.io/github/actions/workflow/status/yuanshi789/xuying-studio-public/ci.yml?label=CI" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Java-21-ED8B00" alt="Java 21" />
  <img src="https://img.shields.io/badge/Next.js-16-000000" alt="Next.js 16" />
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README_EN.md">English</a> · <a href="#界面预览">界面预览</a> · <a href="#快速部署docker-compose">快速部署</a>
</p>

**叙影成章**可以部署在自己的电脑或服务器上，把整部短剧的视频整理成分集大纲、核心事件和人物小传。你也可以直接导入已有的 Excel 大纲，写下改编要求，再分别导出原稿、替换稿和替换对照表。

<p align="center">
  <img src="docs/images/rewrite-example.webp" alt="改写示意：把《雾港回声》的灯塔换成《雪线回声》的气象站，兄妹的暗号从三声短哨变成三下冰镐敲击声" width="960" />
</p>

**改写示意**：把故事从海港搬到雪山，兄妹的暗号从短哨换成了冰镐声。第 1 集埋下的伏笔，怎么在第 6、7 集接回来？

## 界面预览

下面用一部虚构的 7 集短剧《雾港回声》走一遍流程。截图来自实际界面，项目、进度和剧情均为演示数据。

### 1. 导入整部剧，逐集查看进度

在工作台选择视频文件夹，核对集号后开始提取。图中第 5 集正在生成大纲，第 6 集还在读取视频，这时就可以开始审阅前 4 集的阶段稿。

**已有原稿？** 按 [Excel 大纲模板](ai-fusion-video-web/public/templates/outline-template.xlsx?raw=1) 整理好三张表，点击「导入原文大纲」即可跳过视频提取。

![大纲工作台：7 集中已读取 5 集、生成 4 集，后续将汇总事件与人物并导出表格](docs/images/extraction.webp)

<details>
<summary>查看上传前的集号核对与提取设置</summary>

系统按文件名识别集号。展开清单可以修正集号，右侧可以选择提取模型、调整字数浮动。

![工作台列出 7 个视频文件和识别到的集号，右侧可设置提取模型和字数浮动](docs/images/episode-check.webp)

</details>

### 2. 展开一集，追踪整部剧的线索

第 1 集，林听从旧电台里听见哥哥的求救声。哥哥已失踪三年，电台报出的却是明晚八点。点击集号，展开剧情梗概和本集内容。想知道这段录音后来救了谁，可以接着看「核心事件」和「核心人物」。

![《雾港回声》原文大纲：展开第 1 集查看剧情梗概和本集内容，并预览第 2、3 集简介](docs/images/outline.webp)

<details>
<summary>查看这部剧的 3 个核心事件和 3 位核心人物</summary>

![事件表按集数关联关键人物，人物表列出林听、许渡和林远的身份、经历与结局](docs/images/events-and-cast.webp)

</details>

### 3. 指定改写方向，核对每条改动

在「自动替换」里写下改编要求：

> 把海港寻人故事搬到雪山，保留兄妹暗号和来自明天的求救信号。

《雪线回声》的替换对照表列出每条改动的理由和涉及集数。沿着「三声短哨 → 三下冰镐敲击声」这一行，编辑就能核对三场戏：第 1 集听见暗号，第 6 集发出暗号，第 7 集凭暗号重逢。

![自动替换对照表：灯塔改为气象站，短哨改为冰镐声，渡轮避礁改为登山队避开雪崩带](docs/images/rewrite.webp)

<details>
<summary>已有自己的替换表？查看如何确认改写范围</summary>

在项目片单上传 XLSX 替换表。若规则只写了「揭晓身世时」而没有明确集号，系统会标出需要确认的行。编辑核对后再继续生成。

![按表替换：核对内容类型和涉及集号，确认第 4、7 集的道具替换规则](docs/images/scope-review.webp)

</details>

### 4. 在项目片单核对两版，导出 Excel

按「处理中」「待核对」「已完成」筛选项目。同一行可以分别打开原稿和替换稿，也能下载自动替换的对照表。大纲工作簿保留「原文大纲」「核心事件」「核心人物」三张表，方便编剧和编辑继续审稿。

![项目片单：按状态筛选短剧，在同一行查看原文大纲、替换方式、替换稿和下载入口](docs/images/projects.webp)

## 项目简介

除了大纲提取和改写，叙影成章还提供项目管理、剧本与分镜工作区、素材管理、模型接入和 Agent 工作流。

本公开仓库来自本机可运行版本，包含当前源码、数据库迁移、测试、Docker 组件、模型能力预设、提示词和可复现的启动说明。仓库**不包含 API Key、密码、用户数据、视频原片、运行数据库、历史验收证据或私有服务器部署资料**；这些内容必须由使用者在自己的环境中配置。

> **重要边界**：模型输出质量、可用模型、接口额度和响应速度取决于你配置的服务商。项目本身不预置任何生产密钥，也不会把本机配置上传到仓库。

## 能做什么

### 剧集大纲工作流

- **从视频提取原文大纲**：选择整部剧的视频文件夹，识别集号并上传；按模型能力选择图片 Base64 抽帧或视频 Base64 输入。
- **导入已有原稿**：上传三表 XLSX 原文大纲，保留原始文件和模板结构。
- **自动替换**：以整部剧为范围设计替换方案，逐集改写，经过字数校验、质量审校和核心表汇总后导出。
- **按表替换**：上传自有 XLSX 替换表，匹配适用集数；范围不明确时进入人工核对，不把未确认的集数直接交给模型。
- **可恢复处理**：保存任务阶段、原始输入指纹、模型配置和完成检查点；失败时只重试未完成或未通过的阶段。
- **Excel 交付**：导出原稿、替换稿和对照表，保留模板列宽、字号、冻结表头及三张核心表。

### 通用 AI 创作平台

- 项目、成员与角色权限管理。
- 按分集和场景组织剧本、分镜和素材。
- 图片与视频生成任务管理。
- Agent、Skill、MCP 和子 Agent 工作区。
- OpenAI-compatible、Anthropic、Gemini、DashScope、Ollama 等服务接入能力（实际可用能力取决于服务端协议和模型权限）。
- 本地磁盘或 S3-compatible 对象存储。

## 工作流示意

<p align="center">
  <img src="docs/images/workflow.svg" alt="视频到大纲再到替换稿的工作流" width="960" />
</p>

## 技术栈

<p align="center">
  <img src="docs/images/architecture.svg" alt="叙影成章系统架构图" width="960" />
</p>

| 层 | 技术 |
| --- | --- |
| Web 前端 | Next.js 16、React 19、TypeScript、Tailwind CSS 4、Base UI / Shadcn、Zustand |
| Java 后端 | Java 21、Spring Boot 3.5、Spring Security、Spring AI、AgentScope、MyBatis-Plus |
| 数据与迁移 | MySQL 8、Redis、Flyway |
| 媒体 | FFmpeg、FFprobe、本地文件或 S3-compatible 存储 |
| 辅助服务 | Python、Whisper、OCR / 字幕证据服务、可选的 Codex runner |
| 部署 | Docker Compose、Nginx；Apple Silicon macOS 另有本机工作室入口 |

## 快速部署：Docker Compose

这是最容易在新机器上复现的方式。需要安装 Docker Engine 和 Docker Compose v2。

```bash
git clone https://github.com/yuanshi789/xuying-studio-public.git
cd xuying-studio-public
cp .env.example .env
```

编辑 `.env`，至少修改数据库、Redis 和应用密码，然后从源码构建并启动：

```bash
docker compose -f docker-compose.build.yml up -d --build
docker compose -f docker-compose.build.yml ps
```

打开 <http://localhost:8080>，按照初始化向导创建管理员。查看日志：

```bash
docker compose -f docker-compose.build.yml logs -f backend
```

停止服务：

```bash
docker compose -f docker-compose.build.yml down
```

仓库也保留了 `docker-compose.yml` 作为预构建镜像部署模板；新 fork 默认应优先使用 `docker-compose.build.yml`，因为预构建镜像的命名空间和版本策略属于镜像发布者，不会由 GitHub 仓库自动生成。

## 本机开发

### 标准前后端开发

要求：JDK 21、Node.js 20.9+、pnpm 10+、Docker，以及 FFmpeg / FFprobe。

启动 MySQL 和 Redis：

```bash
# Run Compose from the repository root so it reads the root .env file.
cp .env.example .env  # one time; set non-default values first
docker compose -f ai-fusion-video/docker-compose-middleware.yml up -d
```

启动后端：

```bash
cd ai-fusion-video
set -a; . ../.env; set +a
export MYSQL_USERNAME="${MYSQL_USERNAME:-root}"
export MYSQL_PASSWORD="${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}"
./mvnw spring-boot:run
```

另开终端启动前端：

```bash
cd ai-fusion-video-web
cp .env.development.example .env.development
pnpm install --frozen-lockfile
pnpm dev
```

打开 <http://localhost:3000>。前端会把 `/api/**` 和 `/media/**` 代理到 `http://localhost:18080`。

### Apple Silicon 本机工作室入口

本机入口会在当前工作区内隔离 MySQL、Redis、Maven 缓存、媒体文件和随机凭据，不连接本仓库之外的服务器：

```bash
./tools/local-dev.sh prepare   # 第一次准备本机依赖
./tools/studio.sh build        # 编译后端并构建生产前端
./tools/studio.sh start        # 启动本机应用
./tools/studio.sh status
```

打开 <http://127.0.0.1:3300>。停止：

```bash
./tools/studio.sh stop
```

完整说明见 [`tools/local-dev.md`](tools/local-dev.md)。本机视频路径需要 FFmpeg / FFprobe；抽帧路径还需要本地 Whisper 模型，首次使用前请按说明准备本地模型文件。

## 首次配置模型

1. 首次打开页面，在初始化向导创建管理员账号。
2. 进入「管理端 → 模型」，新增兼容服务，填写服务地址和密钥，点击「保存并拉取」。
3. 检查模型的输入能力：原文视频提取需要图片 Base64 或视频 Base64；大纲替换只需要文本对话能力。
4. 在「默认模型」分配原文提取模型和替换模型，或选择由成员手动选择。
5. 先用一集小样本验证输出、额度、延迟和 Excel 导出，再处理长剧。

项目默认不包含任何账号、模型或 API 密钥。密钥只应写入运行环境或管理端配置，不要写进源码、Issue、日志或公开附件。

## 测试与质量检查

后端：

```bash
cd ai-fusion-video
./mvnw -B -ntp test
```

前端：

```bash
cd ai-fusion-video-web
pnpm install --frozen-lockfile
pnpm lint
pnpm exec tsc --noEmit
```

辅助 Python 服务：

```bash
python3 -m unittest discover -s docker/outline-codex/tests -p 'test_*.py'
python3 -m unittest discover -s docker/outline-asr -p 'test_*.py'
```

本机公开打包前检查：

```bash
git diff --check
git status --short
```

公开 CI 默认验证后端干净编译、前端 lint 和 TypeScript；完整 Maven 测试还包含需要 Docker、数据库状态和运行时合同的集成/历史回归场景，应在配置依赖后本地运行。

## 目录结构

```text
.
├── ai-fusion-video/                 # Java / Spring Boot 后端
│   ├── src/main/java/               # 业务代码与 API
│   ├── src/main/resources/          # Flyway、提示词、模型预设、模板
│   └── src/test/                    # Java 单元与契约测试
├── ai-fusion-video-web/             # Next.js 前端
├── docker/                          # OCR、Codex runner、Nginx 组件
├── tools/                           # 本机工作室和媒体工具
├── assets/                          # 项目标识资源
├── docs/                            # 界面截图、架构图与复现说明
├── docker-compose*.yml              # 部署与开发编排
└── .env.example                     # 环境变量模板
```

## 数据与隐私边界

以下内容刻意不进入公开仓库：

- `.env`、随机密码、API Key、Token、Cookie、私有证书和运行日志。
- MySQL / Redis 数据目录、用户账号、上传视频、生成文件和任务检查点。
- 内网地址、SSH 部署脚本、生产发布目录和服务器清理工具。
- 历史验收证据、真实剧集名称、原始工作簿和包含本机路径的调试材料。

如果你要公开自己的样例，请先确认拥有视频、剧本、人物和图片素材的传播权，并删除 EXIF、文件路径和访问令牌。

## 贡献与安全

- 普通功能建议请提交 Issue 或 Pull Request，并附上可复现步骤和脱敏日志。
- 不要在公开 Issue 中粘贴 API Key、密码、Token、Cookie 或完整配置文件。
- 安全漏洞请优先使用 GitHub Security Advisories，不要公开发布可利用细节。
- 贡献前请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 和 [`SECURITY.md`](SECURITY.md)。

## License

本项目使用 [MIT License](LICENSE)。第三方模型、字体、图片、Docker 镜像和服务商 SDK 仍受各自许可证或服务条款约束。
