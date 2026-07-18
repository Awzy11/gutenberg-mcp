FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY gutenberg_server.py .

RUN useradd -m -u 1000 mcpuser
USER mcpuser

ENTRYPOINT ["python", "gutenberg_server.py"]
