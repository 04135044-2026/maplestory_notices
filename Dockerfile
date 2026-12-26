FROM python:3.12-slim-bookworm
WORKDIR /opt/maple
RUN pip install --no-cache-dir uv==0.9.18
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY app/ app/
COPY migrations/ migrations/
COPY alembic.ini ./
COPY eval/reward-classes-principles.md eval/qa_recovery.py eval/
RUN useradd --uid 10001 --create-home maple && chown -R maple:maple /opt/maple
ENV PATH="/opt/maple/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
