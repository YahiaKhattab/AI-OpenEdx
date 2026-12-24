FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY static static
COPY scripts scripts
COPY demo demo
RUN useradd --create-home quiz && mkdir data && chown quiz data
USER quiz
EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://localhost:8100/openapi.json')"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]
