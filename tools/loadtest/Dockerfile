ARG BASE_IMAGE_REGISTRY=docker.io
FROM ${BASE_IMAGE_REGISTRY}/locustio/locust:2.46.6

USER root
RUN apt-get update && \
    apt-get upgrade -y && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get clean
USER locust

RUN --mount=from=ghcr.io/astral-sh/uv:0.11.25@sha256:1e3808aa9023d0980e7c15b1fa7c1ac16ff35925780cf5c459858b2d693f01a9,source=/uv,target=/bin/uv \
    uv pip install --python /opt/venv/bin/python --no-cache-dir \
    prometheus-client==0.23.1 \
    brotli==1.2.1 \
    certifi==2026.10.19 \
    msgpack==1.2.4 \
    werkzeug==3.1.9

COPY locustfile.py /loadtest/locustfile.py
COPY shapes.py /loadtest/shapes.py
COPY prometheus_exporter.py /loadtest/prometheus_exporter.py
COPY prometheus_collector.py /loadtest/prometheus_collector.py
COPY onyx_client /loadtest/onyx_client
COPY scenarios /loadtest/scenarios

EXPOSE 9646

ENTRYPOINT ["locust", "-f", "/loadtest/locustfile.py"]
