FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VAANI_DB=/data/vaani.db
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py upi.py otp.py ./
COPY static ./static
RUN mkdir -p /data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')" || exit 1
# one process on purpose: logins and conversations are kept in memory
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
