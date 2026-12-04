FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/requirements-local.txt ./
RUN python -m pip install --no-cache-dir -r requirements-local.txt
COPY backend/pyproject.toml ./
COPY backend/src ./src
RUN python -m pip install --no-cache-dir --no-deps . && python -m pip check
USER 65534:65534
CMD ["python", "-m", "nimbus.local", "worker"]
