FROM python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base

FROM base AS builder
WORKDIR /build
# python-miio pulls in netifaces, which needs a C compiler on Python 3.12.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --prefer-binary --prefix=/install -r requirements.txt

FROM base
WORKDIR /app
COPY --from=builder /install/ /usr/local/
COPY mi_mqtt.py .
# Exercise both architectures without reading config.yaml or contacting a broker.
RUN python -m pip check \
    && python -m py_compile mi_mqtt.py \
    && python -c "import yaml; from miio import AirPurifier, AirPurifierMiot; from paho.mqtt.client import Client; Client('build-smoke-test')"
CMD ["python", "-u", "/app/mi_mqtt.py"]
