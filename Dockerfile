FROM python:3.13-slim AS build
WORKDIR /app
RUN pip install --no-cache-dir "uv>=0.11,<0.12"
COPY . .
RUN uv sync --compile-bytecode --frozen --no-dev --package docs-agent-evals --extra chat --no-editable

FROM python:3.13-slim
RUN useradd --uid 1000 docs-agent && install -d -o docs-agent /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER docs-agent
WORKDIR /data
VOLUME /data
EXPOSE 8000
HEALTHCHECK --start-period=10s CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000'))"]
CMD ["docs-agent", "serve", "--create", "--host", "0.0.0.0"]
