# Reproducibility notes

This document records the supported paths for rebuilding the public repository from a clean checkout.

## Docker path

The source-built Compose stack is the reference path:

```bash
cp .env.example .env
# edit .env and set non-default passwords
docker compose -f docker-compose.build.yml up -d --build
docker compose -f docker-compose.build.yml ps
```

The first boot runs Flyway migrations and exposes the web entry through Nginx on port 8080. Do not publish MySQL or Redis ports to the public internet.

## Standard source path

- JDK 21
- Node.js 20.9 or newer
- pnpm 10 or newer
- Docker Engine / Compose v2 for MySQL and Redis
- FFmpeg and FFprobe for media operations

```bash
# Run Compose from the repository root so it reads the root .env file.
cp .env.example .env  # one time; set non-default values first
docker compose -f ai-fusion-video/docker-compose-middleware.yml up -d
cd ai-fusion-video
set -a; . ../.env; set +a
export MYSQL_USERNAME="${MYSQL_USERNAME:-root}"
export MYSQL_PASSWORD="${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}"
./mvnw -B -ntp test
./mvnw spring-boot:run

# in another terminal
cd ai-fusion-video-web
cp .env.development.example .env.development
pnpm install --frozen-lockfile
pnpm lint
pnpm exec tsc --noEmit
pnpm dev
```

## Apple-Silicon local studio

The launcher is intended for Apple Silicon macOS and stores generated runtime material under the ignored `data/` directory:

```bash
./tools/local-dev.sh prepare
./tools/studio.sh build
./tools/studio.sh start
```

The browser entry is `http://127.0.0.1:3300`; backend health is available at `http://127.0.0.1:18080/api/system/init/status`.

- The public mirror intentionally omits fixture files tied to real business samples; use synthetic inputs for local regression and keep customer media/workbooks outside the checkout.

## Model configuration

The application intentionally has no default production model or credential. After setup, add a provider in the admin UI and select model capabilities explicitly. Video extraction and outline replacement are separate assignments.

## Verification boundaries

A clean build proves that the code, migrations, frontend, and service wiring are reproducible. It does not prove that a particular external model provider accepts every media format or produces identical text.

The public CI workflow performs a clean backend package build and frontend static checks. The complete Maven test suite includes integration and legacy workflow cases that require additional runtime services and local fixtures. Provider accounts, model versions, quota, latency, and network policy remain external inputs.
