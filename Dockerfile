# Linux CPython 3.11 build. Retain the project lock and resolve extra
# Linux-specific dependencies with pip's normal dependency checks.
FROM python:3.11-slim-bookworm AS backend
WORKDIR /app
# Optional public mirrors for package installation during the build.
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST=
ARG APT_MIRROR=
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/data \
    SKILLS_DIR=/app/skills \
    HF_HOME=/app/model-cache \
    EMBEDDING_DEVICE=cpu \
    PAPER_ASSISTANT_BROWSER=/browser-unavailable
RUN if [ -n "$APT_MIRROR" ]; then \
        sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 assistant \
    && useradd --uid 10001 --gid assistant --create-home assistant
COPY backend/requirements.lock.txt /app/backend/requirements.lock.txt
# Resolve the CPU-specific PyTorch wheel separately from the other wheels.
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN python -m pip install --no-cache-dir --only-binary=:all: \
        -c backend/requirements.lock.txt \
        filelock typing-extensions sympy networkx jinja2 fsspec \
    && python -m pip install --no-cache-dir --only-binary=:all: \
        --extra-index-url ${TORCH_INDEX_URL} \
        -c backend/requirements.lock.txt 'torch==2.14.1+cpu' \
    && python -m pip install --no-cache-dir --only-binary=:all: -r backend/requirements.lock.txt
# The worker invokes this interpreter with a fresh HOME and an allowlisted
# environment. Keep upstream CLI dependencies outside the application environment.
ENV PAPER_ASSISTANT_AGENT_REACH_PYTHON=/opt/agent-reach/bin/python
RUN python -m venv /opt/agent-reach \
    && /opt/agent-reach/bin/python -m pip install --no-cache-dir \
       "agent-reach @ https://codeload.github.com/Panniantong/Agent-Reach/tar.gz/8d9ecc1f5521fe7d223cde782aaa4005695e2671#sha256=fde315ff6c5b44d3c877248db80f6a8a53a388c6e63736e5fcb55b53e0bac988" \
    && /opt/agent-reach/bin/python -m pip check \
    && /opt/agent-reach/bin/python -I -m agent_reach.cli --help
COPY backend /app/backend
COPY skills /app/skills
RUN python -m pip install --no-cache-dir /app/backend \
    && python -m pip check \
    && python -c "import torch; assert torch.version.cuda is None, 'CPU-only Torch required'; print('Torch CPU:', torch.__version__)" \
    && python -c "import importlib.resources as r; assert r.files('paper_assistant').joinpath('templates/report.html.j2').is_file()" \
    && mkdir -p /app/data /app/model-cache \
    && chown -R assistant:assistant /app/data /app/model-cache
USER assistant
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "paper_assistant.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

FROM node:22-bookworm-slim AS web-build
WORKDIR /app/frontend
RUN corepack enable && corepack prepare pnpm@11.25.0 --activate
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml frontend/.npmrc ./
RUN pnpm install --frozen-lockfile
COPY frontend /app/frontend
RUN pnpm build

FROM nginx:stable-bookworm AS web
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /app/frontend/dist /usr/share/nginx/html
EXPOSE 80
