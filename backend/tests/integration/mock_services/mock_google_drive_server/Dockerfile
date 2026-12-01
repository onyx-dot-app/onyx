# Registry prefix for base images. Defaults to Docker Hub; CI overrides this to the ECR
# pull-through cache (<account>.dkr.ecr.us-east-2.amazonaws.com/docker-hub) to avoid Docker
# Hub rate limits.
ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app

RUN pip install --no-cache-dir fastapi uvicorn pydantic cryptography python-docx python-pptx

COPY ./mock_gdrive /app/mock_gdrive

CMD ["uvicorn", "mock_gdrive.app:app", "--host", "0.0.0.0", "--port", "9650", "--timeout-keep-alive", "120"]
