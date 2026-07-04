FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md /app/
COPY src /app/src

RUN pip install --no-cache-dir .

RUN mkdir -p /app/data /app/images /app/logs

ENTRYPOINT ["python", "-m", "src.main"]
CMD ["sync"]

