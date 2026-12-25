<p align="center">
  <img src="assets/logo.png" alt="Xuying Studio logo" width="80" />
</p>

<h1 align="center">Xuying Studio · 叙影成章</h1>

<p align="center">
  A self-hosted AI outlining workspace for short-drama writers and editors
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/yuanshi789/xuying-studio-public" alt="MIT License" /></a>
  <a href="https://github.com/yuanshi789/xuying-studio-public/actions"><img src="https://img.shields.io/github/actions/workflow/status/yuanshi789/xuying-studio-public/ci.yml?label=CI" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Java-21-ED8B00" alt="Java 21" />
  <img src="https://img.shields.io/badge/Next.js-16-000000" alt="Next.js 16" />
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong> · <a href="#ui-preview">UI preview</a> · <a href="#quick-deployment-with-docker-compose">Quick start</a>
</p>

**Xuying Studio** turns a folder of episodes into an outline, a timeline of key events, and character profiles. You can also start with an existing Excel outline, describe how you want to adapt the story, and export the original, the rewrite, and a table of changes.

<p align="center">
  <img src="docs/images/rewrite-example-en.webp" alt="Illustrated adaptation: the lighthouse in Fogbound Echoes becomes a weather station in Snowline Echoes. Three taps of an ice axe replace three short whistles." width="960" />
</p>

**Illustrated example:** The story moves from a harbor to a mountain, and the siblings’ secret signal changes from three whistles to three taps of an ice axe. How do you change the clue in episode 1 without losing its payoff in episodes 6 and 7?

## UI preview

Follow *Fogbound Echoes* (雾港回声), a fictional seven-episode mystery. The screenshots show the running application in Chinese. All projects, progress indicators, and story excerpts use demo data.

### 1. Import a series and track each episode

Select a folder, check the episode numbers, and start extraction. Here, the first four drafts are ready, the fifth is being written, and the sixth video is being read. You can start reviewing drafts while the remaining episodes are processing.

**Already have an outline?** Use the [three-sheet Excel template](ai-fusion-video-web/public/templates/outline-template.xlsx?raw=1) and select **Import original outline** to skip video extraction.

![The dashboard shows five of seven videos read and four outlines drafted, with event and cast summaries and Excel export to follow](docs/images/extraction.webp)

<details>
<summary>Check episode numbers and extraction settings before uploading</summary>

The studio reads episode numbers from filenames. Expand the list to correct them, choose a model, or adjust the length tolerance.

![Seven video files with editable episode numbers, a model selector, and a length tolerance setting](docs/images/episode-check.webp)

</details>

### 2. Read one episode and trace a clue across the series

In episode 1, Lin Ting hears her missing brother call for help over an old radio. The timestamp is 8 p.m. tomorrow. Expand the episode to read its synopsis and full outline, then check key events and character profiles to see who heard the signal and when it mattered.

![The first episode of Fogbound Echoes expanded to show its synopsis and outline, followed by summaries of episodes 2 and 3](docs/images/outline.webp)

<details>
<summary>See the three key events and three character profiles</summary>

![Key events with episode ranges and participants, followed by each character’s role, development, and outcome](docs/images/events-and-cast.webp)

</details>

### 3. Describe the adaptation and review each change

Choose **Automatic replacement** and describe what to change and what to keep:

> Move the search for a missing brother from a harbor to a snowy mountain. Keep the siblings’ secret signal and the distress call from tomorrow.

The comparison table for *Snowline Echoes* (雪线回声) lists the reason and affected episodes for each change. Three taps of an ice axe replace the whistles when Lin Ting hears the signal in episode 1, sends it in episode 6, and reunites with her brother in episode 7.

![The rewrite maps the lighthouse to a weather station, whistles to ice axe taps, and a ferry approaching a reef to climbers entering an avalanche zone](docs/images/rewrite.webp)

<details>
<summary>Already have a replacement workbook? Check which episodes a rule applies to</summary>

Upload your own XLSX from the project list. If a rule says only “when the family secret is revealed,” the studio flags that row so an editor can confirm the episode numbers before generation continues.

![Table-driven rewrite awaiting confirmation of a prop change in episodes 4 and 7](docs/images/scope-review.webp)

</details>

### 4. Review both versions and export to Excel

Filter projects by what’s running, what needs review, and what’s complete. Open either outline from the same row or download the automatic rewrite’s comparison table. Each outline workbook has three sheets: episode outlines, key events, and character profiles.

![The project list with status filters, original outlines, rewrite options, revised drafts, and download controls](docs/images/projects.webp)

## Overview

Beyond outlines and rewrites, Xuying Studio includes project management, script and storyboard workspaces, asset management, model integrations, and agent workflows.

This public repository contains the current source tree, database migrations, tests, Docker components, model capability presets, prompts, and reproducible setup instructions. It intentionally does **not** contain API keys, passwords, user data, source videos, runtime databases, historical acceptance evidence, or private server deployment materials. Configure those in your own environment.

> **Important boundary:** model quality, available models, quota, latency, and provider behavior depend on the services you configure. No production credentials are bundled with the project.

## Features

### Episodic outline workflow

- **Extract an original outline from video** by uploading an episode folder and selecting a model-capability-safe path.
- **Import an existing outline** as an XLSX workbook while retaining the original input and template structure.
- **Automatic replacement**: design a season-level replacement plan, rewrite episodes, run length and quality checks, then export the replacement workbook.
- **Table-driven replacement**: upload your own XLSX replacement table; ambiguous episode ranges require explicit review before generation.
- **Resumable processing**: persist stage state, input fingerprints, model configuration, and completion checkpoints; retries only incomplete or rejected stages.
- **Workbook delivery**: export the original outline, replacement outline, and comparison tables while preserving the template layout.

### General AI production workspace

- Projects, members, and role-based permissions.
- Episode and scene-based script and storyboard organization.
- Image and video generation task tracking.
- Agent, Skill, MCP, and sub-agent workspaces.
- OpenAI-compatible, Anthropic, Gemini, DashScope, Ollama, and other provider integrations.
- Local-disk or S3-compatible object storage.

## Workflow

<p align="center">
  <img src="docs/images/workflow.svg" alt="Video to outline and replacement workflow" width="960" />
</p>

## Stack

<p align="center">
  <img src="docs/images/architecture.svg" alt="Xuying Studio architecture" width="960" />
</p>

| Layer | Technology |
| --- | --- |
| Web | Next.js 16, React 19, TypeScript, Tailwind CSS 4, Base UI / Shadcn, Zustand |
| Backend | Java 21, Spring Boot 3.5, Spring Security, Spring AI, AgentScope, MyBatis-Plus |
| Data | MySQL 8, Redis, Flyway |
| Media | FFmpeg, FFprobe, local files or S3-compatible storage |
| Auxiliary services | Python, Whisper, OCR / subtitle evidence service, optional Codex runner |
| Deployment | Docker Compose, Nginx, plus an Apple-Silicon local studio launcher |

## Quick deployment with Docker Compose

Install Docker Engine and Docker Compose v2, then run:

```bash
git clone https://github.com/yuanshi789/xuying-studio-public.git
cd xuying-studio-public
cp .env.example .env
```

Edit `.env` and replace database, Redis, and application passwords. Build from source and start:

```bash
docker compose -f docker-compose.build.yml up -d --build
docker compose -f docker-compose.build.yml ps
```

Open <http://localhost:8080> and create the first administrator through the setup wizard. Follow backend logs with:

```bash
docker compose -f docker-compose.build.yml logs -f backend
```

Stop the stack with:

```bash
docker compose -f docker-compose.build.yml down
```

The repository also includes `docker-compose.yml` as a prebuilt-image template. A new fork should prefer `docker-compose.build.yml`, because prebuilt image namespaces are controlled by the image publisher and are not created automatically by GitHub.

## Local development

### Standard frontend and backend development

Requirements: JDK 21, Node.js 20.9+, pnpm 10+, Docker, FFmpeg, and FFprobe.

Start MySQL and Redis:

```bash
# Run Compose from the repository root so it reads the root .env file.
cp .env.example .env  # one time; set non-default values first
docker compose -f ai-fusion-video/docker-compose-middleware.yml up -d
```

Start the backend:

```bash
cd ai-fusion-video
set -a; . ../.env; set +a
export MYSQL_USERNAME="${MYSQL_USERNAME:-root}"
export MYSQL_PASSWORD="${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}"
./mvnw spring-boot:run
```

In another terminal, start the frontend:

```bash
cd ai-fusion-video-web
cp .env.development.example .env.development
pnpm install --frozen-lockfile
pnpm dev
```

Open <http://localhost:3000>. The Next.js development server proxies `/api/**` and `/media/**` to `http://localhost:18080`.

### Apple-Silicon local studio launcher

The local launcher isolates MySQL, Redis, Maven caches, media files, and random credentials inside the current workspace. It does not connect to a deployment server:

```bash
./tools/local-dev.sh prepare   # one-time local dependency preparation
./tools/studio.sh build        # build the backend and production frontend
./tools/studio.sh start        # start the local studio
./tools/studio.sh status
```

Open <http://127.0.0.1:3300>. Stop it with:

```bash
./tools/studio.sh stop
```

See [`tools/local-dev.md`](tools/local-dev.md) for the full local workflow. Video extraction also needs FFmpeg / FFprobe and a local Whisper model for the frame-and-audio path.

## Configure models

1. Create the first administrator during the setup wizard.
2. Go to **Admin → Models**, add a provider, enter its endpoint and key, then pull the model catalog.
3. Verify input capabilities: original-video extraction needs image Base64 or video Base64; outline replacement only needs text chat capability.
4. Assign extraction and replacement defaults, or let members choose manually.
5. Start with a one-episode sample before processing a long series.

No user, model, or API credential is preconfigured. Keep keys in runtime configuration or the admin settings, never in source files, Issues, logs, or public attachments.

## Tests and checks

Backend:

```bash
cd ai-fusion-video
./mvnw -B -ntp test
```

Frontend:

```bash
cd ai-fusion-video-web
pnpm install --frozen-lockfile
pnpm lint
pnpm exec tsc --noEmit
```

Auxiliary Python services:

```bash
python3 -m unittest discover -s docker/outline-codex/tests -p 'test_*.py'
python3 -m unittest discover -s docker/outline-asr -p 'test_*.py'
```

Before publishing a change:

```bash
git diff --check
git status --short
```

The full Maven suite also contains integration and legacy workflow cases that require Docker, database state, and runtime contracts. Public CI verifies a clean build by default; run the full suite locally after provisioning those dependencies.

The public checkout is designed to be verified from a clean environment. Test counts can change as dependencies and provider contracts evolve; they are not a guarantee for every provider, long-series load, or production throughput.

## Repository layout

```text
.
├── ai-fusion-video/                 # Java / Spring Boot backend
│   ├── src/main/java/               # business logic and APIs
│   ├── src/main/resources/          # Flyway, prompts, model presets, templates
│   └── src/test/                    # Java unit and contract tests
├── ai-fusion-video-web/             # Next.js frontend
├── docker/                          # OCR, Codex runner, and Nginx components
├── tools/                           # local studio and media utilities
├── assets/                          # project branding
├── docs/                            # screenshots, diagrams, and reproducibility notes
├── docker-compose*.yml              # deployment and development stacks
└── .env.example                     # environment template
```

## Data and privacy boundary

The following are intentionally excluded from the public repository:

- `.env`, random passwords, API keys, tokens, cookies, private certificates, and runtime logs.
- MySQL / Redis data, user accounts, uploaded videos, generated files, and task checkpoints.
- Internal addresses, SSH deployment scripts, production release directories, and server cleanup tools.
- Historical acceptance evidence, real drama titles, original workbooks, and debug material containing local paths.
- Regression fixtures bound to real business samples, source videos, workbooks, model responses, or internal acceptance evidence.

Only publish samples for which you have the rights to distribute the video, script, character, and image assets. Remove EXIF metadata, local paths, and access tokens first.

## Contributing and security

- Open an Issue or Pull Request with reproducible steps and redacted logs.
- Never paste API keys, passwords, tokens, cookies, or complete configuration files into public Issues.
- Use GitHub Security Advisories for vulnerabilities instead of publishing exploitable details.
- Read [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md) before contributing.

## License

This project is distributed under the [MIT License](LICENSE). Third-party models, fonts, images, Docker images, and provider SDKs remain subject to their own licenses and terms.
