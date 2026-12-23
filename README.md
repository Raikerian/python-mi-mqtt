# python-mi-mqtt

Publish temperature, humidity and air quality readings from Xiaomi air purifiers to MQTT. For example, a Homebridge [Broadlink RM Pro](https://github.com/kiwi-cam/homebridge-broadlink-rm) air conditioner can use these readings.

## Run the published image

Install Docker and Make on the host and clone this repository. Docker selects the ARM64 or x86-64 image for the host. A 64-bit Raspberry Pi OS installation works with the ARM64 image.

1. Copy the example to a private file with `cp config.yaml config.local.yaml`. Set the MQTT broker, device IPs, [device tokens](https://github.com/merdok/homebridge-miot/blob/main/obtain_token.md), device types and room names. Keep this file out of Git.
2. Use your MQTT broker or start the included Linux broker with `make run-broker`. The default broker accepts anonymous connections on port 1883. Restrict access to trusted clients. The publisher can reach the host broker at `host.docker.internal`.
3. Pull and start the publisher.

```sh
make pull
make run CONFIG_PATH=./config.local.yaml
make logs
```

To upgrade, run `make pull` first. Then use `make stop` and repeat the run command. To use a specific build set `PUBLISHED_IMAGE=ghcr.io/raikerian/python-mi-mqtt:sha-<full-commit-sha>` on the pull command. For a local development build run `make build` in place of `make pull`.

## Container releases

GitHub Actions builds and checks both architectures on pushes to `main` and manual runs on that branch. It publishes `ghcr.io/raikerian/python-mi-mqtt:latest` and a tag for the commit. The image contains the application and dependencies. Supply `/app/config.yaml` through a read-only bind mount at runtime.

## Adding devices

Add a function that reads the device metrics, then register it in `DEVICE_TYPE_MAP` in `mi_mqtt.py`.

## Other commands

- `make logs-broker` follows the broker logs.
- `make stop-broker` stops and removes the local broker container.
- `make clean` removes the local publisher image tag.
