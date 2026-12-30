# systemd layout for one radio, many bots

These units are examples. Adjust paths, user, group, and device to your server.

The important property is **one owner**: only `meshcore-broker` touches the serial
device. Every bot is a separate unit and talks to the broker over localhost.

## Files

| Unit | Role | Can be stopped alone? |
| --- | --- | --- |
| `meshcore-broker.service` | owns `/dev/ttyUSB0`, fans events out | Stopping it stops radio for all bots |
| `example-bot.service` | template for any independent bot | Yes |

## Environment files

`/etc/meshcore/broker.env`

```dotenv
MESHCORE_BROKER_LIVE=1
MESHCORE_BROKER_CHANNELS=1:#general,2:#news,3:#local
```

`/etc/meshcore/example-bot.env`

```dotenv
MYBOT_CHANNELS=1:#general
MYBOT_BROKER_URL=127.0.0.1:41337
# plus the app's own MYBOT_* settings
```

## Install

```bash
sudo install -d -o mesh -g mesh /opt/meshcore-bot-framework
sudo install -m 0644 meshcore-broker.service example-bot.service \
    /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now meshcore-broker
sudo systemctl enable --now example-bot
```

## Operating rules

- **Keep the broker on localhost.** The protocol is unauthenticated JSON over
  TCP; bind `127.0.0.1` (the default) and never expose port `41337` publicly.
  Anyone who can connect to the broker can transmit on your radio.
- Disable a buggy bot without touching the others:

  ```bash
  sudo systemctl stop example-bot
  ```

- The broker is the only unit with the RF live gate. Bots that use
  `*_BROKER_URL` skip their own gate by design.
- If the broker restarts, bots reconnect automatically with backoff.
- Never run a bot with `TRANSPORT=serial` while the broker is running. That is the
  exact conflict the broker exists to prevent.
- Add more bots by copying `example-bot.service` and pointing it at a new
  `EnvironmentFile` and `ExecStart`.
