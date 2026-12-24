FROM python:3.11-slim-bookworm AS tools

ARG CODEX_BINARY_SHA256
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CODEX_BIN=/usr/local/bin/codex \
    SOURCE_ROOT=/source \
    RUN_ROOT=/runner-state/runs \
    CODEX_HOME=/runner-state/codex-home \
    RUNNER_HOST=0.0.0.0 \
    RUNNER_PORT=8093

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates tini git ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 runner \
    && useradd --uid 10001 --gid runner --create-home runner \
    && mkdir -p /runner-state/runs /runner-state/codex-home /opt/outline-codex \
    && chown -R runner:runner /runner-state

# Release tooling copies only the installed 0.153.4 native executable here.
# User Codex configuration, sessions and credentials are never in the context.
COPY codex-runtime /opt/codex
RUN test -n "$CODEX_BINARY_SHA256" \
    && echo "$CODEX_BINARY_SHA256  /opt/codex/bin/codex" | sha256sum -c - \
    && chmod 755 /opt/codex/bin/codex \
    && ln -s /opt/codex/bin/codex /usr/local/bin/codex \
    && ln -s /opt/codex/bin/codex /usr/local/bin/apply_patch \
    && codex --version

WORKDIR /opt/outline-codex
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

FROM tools AS runtime
COPY *.py ./
COPY skills ./skills
USER runner
EXPOSE 8093
ENTRYPOINT ["/usr/bin/tini", "-g", "--"]
CMD ["python3", "server.py"]
