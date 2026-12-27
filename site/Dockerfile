FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY account_routes.py route_lock.py native.py egress.py proxy_transport.py studio_admin.py gateway.py monitor.py operations.py dispatch.py inspector.py vitals.py netcheck.py network_setup.py ./
RUN chmod 0444 /app/*.py
USER 65532:65532
CMD ["python", "-m", "uvicorn", "gateway:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--no-access-log", "--limit-concurrency", "64"]
