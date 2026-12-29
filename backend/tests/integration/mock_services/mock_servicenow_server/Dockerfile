# Registry prefix for base images. Defaults to Docker Hub; CI overrides this to the ECR
# pull-through cache (<account>.dkr.ecr.us-east-2.amazonaws.com/docker-hub) to avoid Docker
# Hub rate limits.
ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

WORKDIR /app

# Exact versions, as in the repo's uv.lock, so a new release cannot change the
# mock between runs.
RUN pip install --no-cache-dir \
    fastapi==0.133.1 \
    starlette==1.3.1 \
    pydantic==2.12.5 \
    uvicorn==0.49.0 \
    cryptography==50.0.0 \
    certifi==2026.10.19 \
    python-multipart==0.0.32

COPY ./mock_servicenow /app/mock_servicenow

ENV MOCK_SN_BIND=0.0.0.0 \
    MOCK_SN_PORT=9660 \
    MOCK_SN_TLS_DIR=/tls

CMD ["python", "-m", "mock_servicenow"]
