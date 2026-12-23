# python-mi-mqtt

Publish temperature, relative humidity and air quality readings from Xiaomi air purifiers to MQTT. A native Homebridge installation can consume the readings with [Broadlink RM Pro](https://github.com/kiwi-cam/homebridge-broadlink-rm).

[Published images](https://github.com/Raikerian/python-mi-mqtt/pkgs/container/python-mi-mqtt) run on 64-bit Linux ARM64 and x86-64. GitHub Actions tests both architectures. Releases on `main` publish `latest` and `sha-<commit>`. Choose the **multi-platform digest** from the reviewed release for deployment.

## Deploy on Linux

Use a recent Docker Engine (28 or newer), Docker Compose with `up --wait` and GNU Make. Commands below assume rootful Docker on a dedicated Linux host and trusted, reviewed project files. The containers themselves run as unprivileged users. Configuration and credentials stay on the host outside the repository.

- The publisher connects to `mosquitto:1883` inside a dedicated Docker bridge and needs outbound access to the purifiers.
- Mosquitto publishes `127.0.0.1:1883` for clients on the host. Keep this unencrypted listener local. Do not forward it to the LAN.
- Each service has a read-only root filesystem, no Linux capabilities and two rotating 2 MB local logs. The broker writes persistent state under the private directory. The publisher uses temporary memory for health status.

### 1. Configure a fresh installation

Start in the repository root. If migrating from an earlier setup, read [Migration](#migration) first. These commands create a **new** directory and stop if it exists.

```sh
(
  set -eu
  cfg=/etc/python-mi-mqtt
  sudo mkdir -m 0700 "$cfg"
  sudo install -m 0600 -o 10001 -g 10001 config.example.yaml "$cfg/config.yaml"
  sudo install -m 0600 -o 1883 -g 1883 mosquitto.conf.example "$cfg/mosquitto.conf"
  sudo install -m 0600 -o 1883 -g 1883 acl.example "$cfg/acl"
  sudo install -d -m 0700 -o 1883 -g 1883 "$cfg/data" "$cfg/init"
  sudo install -m 0600 /dev/null "$cfg/deploy.env"
)
```

Edit `/etc/python-mi-mqtt/deploy.env`. Replace the digest placeholder with the 64 hexadecimal characters following `sha256:`. Keep the previous digest for rollback.

```dotenv
MI_MQTT_CONFIG_DIR=/etc/python-mi-mqtt
PUBLISHED_IMAGE=ghcr.io/raikerian/python-mi-mqtt@sha256:<reviewed-index-digest>
```

### 2. Set broker credentials and permissions

Use different strong passwords for the publisher and each room. This one-time setup uses interactive password prompts and only mounts the temporary `init` directory. Run it after entering a valid image reference. `-c` creates a new password file. Do not use it on an existing password database.

```sh
(
  set -eu
  cfg=/etc/python-mi-mqtt
  broker=$(sudo docker compose --env-file "$cfg/deploy.env" -f compose.yaml config --images mosquitto)
  create_account() {
    sudo docker run --rm -it --network none --read-only --user 1883:1883 \
      --cap-drop ALL --security-opt no-new-privileges:true \
      --mount "type=bind,src=$cfg/init,dst=/work" \
      "$broker" mosquitto_passwd "$@"
  }
  create_account -c /work/passwords publisher
  create_account /work/passwords bedroom
  create_account /work/passwords livingroom
  sudo chmod 0600 "$cfg/init/passwords"
  sudo mv -n "$cfg/init/passwords" "$cfg/passwords"
  sudo rmdir "$cfg/init"
)
```

Edit the private copies of `config.yaml` and `acl`. Preserve their permissions and owners. Use the publisher password in `mqtt.password`, and supply the [device tokens](https://github.com/merdok/homebridge-miot/blob/main/obtain_token.md), addresses and room identifiers for your devices. The application also supports `mqtt.password_file` in place of `mqtt.password` if you mount a separate read-only file readable by UID 10001.

Topic names are case-sensitive. Preserve the leading slash in `/<room>/<type>/<metric>`. The examples use `airpurifier` and `airpurifiermiot`. Each device sends `temperature`, `humidity` and `aqi`. Keep the exact topic permissions in `acl` synchronized with your devices.

For a host-side Broadlink integration, set `mqttURL` to `mqtt://127.0.0.1:1883`. Use the corresponding room account and password in `mqttUsername` and `mqttPassword`. Each example room may read its own temperature and humidity. Only the publisher may write sensor values.

### 3. Pull, run and verify

```sh
sudo make check
sudo make deploy
sudo make status
```

`make deploy` pulls pinned images before applying the configuration. `make status` shows container and health state. Check fresh readings in each subscriber for at least one polling interval after startup. The publisher tracks complete device reads and QoS 1 publish acknowledgements. Its health check allows an initial grace period of 90 seconds or three polling intervals, whichever is longer. After that, each device needs both a successful read and an acknowledged batch within the last three polling intervals. Verify subscriber delivery independently, especially after ACL edits. Measurements are non-retained. A client that reconnects may wait for a new polling cycle.

## Updates and operations

| Command | Effect |
| --- | --- |
| `sudo make logs` | Follow publisher events. |
| `sudo make logs-broker` | Follow broker connections and authentication errors. Keep logs private. |
| `sudo make pull` | Download images without replacing the containers. |
| `sudo make run` | Apply the pinned deployment and wait for startup. |
| `sudo make reload` | Recreate both services to pick up edited bind-mounted files. This briefly interrupts MQTT. |
| `sudo make stop` | Stop both containers while preserving data. |
| `make build` | Build a local development image. The pinned deployment stays unchanged. |

For an upgrade, save the last working `deploy.env`, Compose file and private configuration. Update the digest, run `sudo make deploy` and verify subscriber delivery. To roll back, restore those copies and run `sudo make pull` followed by `sudo make reload`. Use `DEPLOY_ENV=/absolute/path/to/deploy.env` to select another deployment file. Back up credentials and device tokens only to protected storage.

For development, use Docker to run the offline unit tests during the build. The hash-checked runtime and build requirements target Linux CPython 3.12 on ARM64 and x86-64.

## Migration

Before replacing an older standalone publisher and host-networked broker, back up their configuration and data. Prepare the new files in a separate directory and run `sudo make pull`. Plan one short outage to stop the old containers and free the names `eclipse-mosquitto` and `mi_mqtt_publisher`. Preserve the stopped containers under temporary names for rollback. If reusing Mosquitto persistence, copy it after the old broker stops, give UID 1883 write access, and review retained topics before use. Update Homebridge credentials, then start the new stack and verify both rooms. Keep only one copy of the publisher active.
