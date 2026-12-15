# Registry prefix for base images. Defaults to Docker Hub; CI overrides this to the ECR
# pull-through cache (<account>.dkr.ecr.us-east-2.amazonaws.com/docker-hub) to avoid Docker
# Hub rate limits.
ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app

# Exact versions, as in the repo's uv.lock, so a new release cannot change the
# mock between runs.
RUN pip install --no-cache-dir \
    fastapi==0.133.1 \
    starlette==1.3.1 \
    pydantic==2.12.5 \
    uvicorn==0.49.0 \
    cryptography==50.0.0 \
    python-docx==1.2.0 \
    python-pptx==0.6.23

COPY ./mock_gdrive /app/mock_gdrive

CMD ["uvicorn", "mock_gdrive.app:app", "--host", "0.0.0.0", "--port", "9650", "--timeout-keep-alive", "120"]
