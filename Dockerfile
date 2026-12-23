FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

# The app runs without root and writes its SQLite file only in /data.
RUN useradd --uid 10001 --no-create-home shop && mkdir /data && chown shop /data
USER shop
ENV MOSTRADOR_DB=/data/mostrador.db

# 9000 is the phone simulator, 8000 is the agent (webhook and operator console).
EXPOSE 8000 9000
CMD ["mostrador", "demo", "--host", "0.0.0.0"]
