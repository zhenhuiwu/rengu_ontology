FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /app
RUN addgroup --system --gid 10001 appgroup && adduser --system --uid 10001 --ingroup appgroup appuser
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
COPY . .
RUN chown -R appuser:appgroup /app
USER appuser
EXPOSE 8000
CMD ["sh", "-c", "if [ \"${RENGU_RUN_MIGRATIONS_ON_START:-false}\" = \"true\" ]; then uv run --no-dev alembic upgrade head; fi && exec uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=\"${RENGU_TRUSTED_PROXIES:-127.0.0.1,172.16.0.0/12}\""]
