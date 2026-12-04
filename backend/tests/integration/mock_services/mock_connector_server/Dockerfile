# Registry prefix for base images. Defaults to Docker Hub; CI overrides this to the ECR
# pull-through cache (<account>.dkr.ecr.us-east-2.amazonaws.com/docker-hub) to avoid Docker
# Hub rate limits.
ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app

# Exact versions, as in the repo's uv.lock: an unpinned install picks up each new
# release, and fastapi 0.165 with opentelemetry-api 1.46.0 failed every request.
RUN pip install --no-cache-dir \
    fastapi==0.133.1 \
    starlette==1.3.1 \
    pydantic==2.12.5 \
    uvicorn==0.49.0

COPY ./main.py /app/main.py

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
