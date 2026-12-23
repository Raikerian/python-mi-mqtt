FROM python:3.15.3-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS base

FROM base AS builder
WORKDIR /build
# python-miio pulls in netifaces, which needs a C compiler on Python 3.12.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-build.txt requirements.txt ./
# Install pinned build tools once. Source builds must use these same backends.
RUN python -m pip install --no-cache-dir --require-hashes -r requirements-build.txt \
    && python -m pip install --no-cache-dir --no-build-isolation --require-hashes \
        --prefix=/install -r requirements.txt

FROM base AS dependencies
WORKDIR /app
COPY --from=builder /install/ /usr/local/
USER 10001:10001
RUN --network=none python -B -m pip --no-cache-dir check \
    && python -B -c "import yaml; from miio import AirPurifier, AirPurifierMiot; from paho.mqtt.client import Client, CallbackAPIVersion; Client(CallbackAPIVersion.VERSION2, client_id='build-smoke-test')"

FROM dependencies AS runtime
COPY mi_mqtt.py .
# Test the shipping interpreter, dependencies and application without a network,
# user configuration, credentials or test files in the resulting image.
RUN --network=none --mount=type=bind,source=tests,target=/app/tests,ro \
    test -s tests/test_publisher.py && python -B -m unittest discover -s tests -v
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=2 \
    CMD ["python", "-B", "-u", "/app/mi_mqtt.py", "--healthcheck"]
CMD ["python", "-B", "-u", "/app/mi_mqtt.py"]
