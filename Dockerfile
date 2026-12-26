FROM python:3.12-slim AS build
WORKDIR /app
RUN pip install --no-cache-dir poetry==2.4.1
COPY pyproject.toml poetry.lock poetry.toml README.md ./
RUN poetry install --only main --no-root --no-interaction
COPY src ./src
RUN poetry install --only main --no-interaction

FROM python:3.12-slim
WORKDIR /app
RUN useradd --system app
COPY --from=build /app /app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER app
