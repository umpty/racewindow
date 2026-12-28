FROM python:3.13-slim
RUN pip install --no-cache-dir flask==3.1.2 gunicorn==23.0.0
WORKDIR /app
COPY app.py .
