FROM python:3.12-slim

# 纯标准库实现，不装任何依赖
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    AUDIT_NO_BROWSER=1 \
    AUDIT_MAX_PAGES=12

WORKDIR /app
COPY . /app

RUN useradd -m -u 1000 app && chown -R app:app /app
USER app

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8080'), timeout=6)"

CMD ["python", "app.py"]
