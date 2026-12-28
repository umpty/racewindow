FROM python:3.15-slim
RUN pip install --no-cache-dir gunicorn==27.0.1 pg8000==1.31.8
WORKDIR /lab
COPY tests/shop.py tests/lab/app.py tests/
RUN touch tests/__init__.py
ENV PYTHONPATH=/lab
