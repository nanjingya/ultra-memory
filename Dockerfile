FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY ultra_memory ./ultra_memory

RUN pip install --no-cache-dir -e .

ENV ULTRA_MEMORY_HOME=/data
VOLUME ["/data"]
EXPOSE 3200 3210

CMD ["python3", "-m", "ultra_memory", "mcp", "--http", "--host", "0.0.0.0", "--port", "3200"]
