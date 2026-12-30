<div align="center">

# fbchat-muqit Facebook & Messenger API

![PyPI - Python Version](https://img.shields.io/pypi/pyversions/fbchat-muqit)
![PyPI - Version](https://img.shields.io/pypi/v/fbchat-muqit)
[![License: GPLv3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

**fbchat-muqit** is an unofficial asynchronous Python client for Facebook and
Messenger. It supports ordinary Messenger threads and end-to-end encrypted
(E2EE) one-to-one conversations (From version 1.2.3) through the same public `Client`. As an
unofficial API, use it responsibly and preferably with a test account.

</div>

## Documentation

Full documentation, API reference, guides and examples:
<https://fbchat-muqit.readthedocs.io/>.

## Installation

Python 3.10 or newer is required.

```bash
pip install fbchat-muqit
```

Latest development version:

```bash
pip install git+https://github.com/togashigreat/fbchat-muqit.git
```

## Prerequisites

- Python 3.10+
- A Facebook account (a test/dummy account is recommended)
- A browser cookie export for that account, saved as JSON (`cookies.json`)
- For E2EE: a per-account SQLite device store (see below); E2EE dependencies
  are installed automatically with the package

For login, log in to Facebook in a browser and use the
[C3C cookie extension](https://github.com/c3cbot/c3c-ufc-utility) to export the
account cookies to `cookies.json`. Keep the cookie file private: anyone with
it can act as your account.

## Public API layout

`Client` composes three collaborators instead of inheriting their methods:

| Attribute | Purpose |
| --- | --- |
| `client.messenger` | Messenger operations — ordinary and encrypted sends, media, reactions, history, settings, thread management |
| `client.facebook` | Facebook operations — posts, photo uploads, reactions and friend requests |
| `client.events` | Event registration — decorators, `message_handler` and listener management |

The client root exposes authentication, lifecycle, `uid`, `name` and presence
helpers. For example use `client.messenger.send_message(...)`,
`client.facebook.publish_post(...)` and `@client.events.message_handler`.

## Quick start

### Decorator style

The `message_handler` decorator receives canonical `Message` objects from both
ordinary and encrypted threads:

```python
from fbchat_muqit import Client

client = Client(cookies_file_path="cookies.json")

@client.events.message_handler
async def on_message(message):
    if message.sender_id != client.uid and message.body is not None:
        # Sends over the correct transport for this thread automatically.
        await client.messenger.send_message(message.body, message.thread_id)

client.run()
```

`client.events.message_handler` is shorthand for
`@client.events.event(EventType.INCOMING_MESSAGE)`. You can also register
specific event types:

```python
from fbchat_muqit import Client, EventType

client = Client(cookies_file_path="cookies.json")

@client.events.event(EventType.MESSAGE)
async def on_message(message):
    print(message.thread_id, message.sender_id, message.text)

@client.events.event(EventType.MESSAGE_REACTION)
async def on_reaction(event):
    print(event.sender_id, event.emoji, event.message_id)

client.run()
```

A bare `@client.events.event` infers the event type from an `on_<name>`
function name, for example `on_message` or `on_typing`. Explicit
`EventType` values are safer when the function name is custom.

### Subclass style

Subclass `Client` and override `on_*` hooks. Methods on the client are reached
through `self.messenger` / `self.facebook`:

```python
from fbchat_muqit import Client, Message


class EchoClient(Client):
    async def on_message(self, message: Message):
        if message.sender_id != self.uid and message.body is not None:
            await self.messenger.send_message(message.body, message.thread_id)


EchoClient(cookies_file_path="cookies.json").run()
```

See the [event guide](https://fbchat-muqit.readthedocs.io/en/latest/guides/handling-events.html)
for all event types and delivery rules.

### Async usage

In asynchronous code, use `async with` for HTTP-only work (fetching data and
sending messages), or call `listen()` to receive events:

```python
import asyncio
from fbchat_muqit import Client


async def main():
    async with Client(cookies_file_path="cookies.json") as client:
        messages = await client.messenger.fetch_thread_messages(
            thread_id="123456789", message_limit=10
        )
        for message in messages or []:
            print(message.sender_id, message.text)


asyncio.run(main())
```

`async with Client(...)` authenticates over HTTP only. To receive live events
in async code, call `await client.listen()`, or call `await client.connect()`
and later `await client.stop_listening()` / `await client.close()`.

## Encrypted (E2EE) messaging

`client.messenger.send_message` classifies a thread on the server before
sending: encrypted threads go through the E2EE session, ordinary threads use
ordinary MQTT/GraphQL. If a thread cannot be classified the call raises rather
than guessing a transport. Replies, media, reactions, unsend, edit (E2EE-only),
typing and read receipts use the same methods and canonical `Message` model.

E2EE devices are stored in one SQLite key-store file per account/device. The
default path is:

```text
$XDG_DATA_HOME/fbchat-muqit/e2ee/<uid>.sqlite
# or, when XDG_DATA_HOME is unset:
~/.local/share/fbchat-muqit/e2ee/<uid>.sqlite
```

With the default `e2ee=None`, the client starts the encrypted session
automatically when that file already exists and **never registers a new
device**. To opt in on first run (the store is empty or missing), pass
`e2ee=True`; later runs reuse the same store. To choose a store path
explicitly:

```python
from pathlib import Path
from fbchat_muqit import Client, E2EESessionConfig

client = Client(
    cookies_file_path="cookies.json",
    e2ee_config=E2EESessionConfig(
        store_path=Path("~/.local/share/fbchat-muqit/e2ee/1234567890.sqlite").expanduser(),
        allow_registration=False,  # set True only for first-run enrollment
    ),
)
```

Important database notes:

- Use exactly one SQLite database per account/device and reuse it across runs.
- The database contains private keys and Signal session state. Treat it like a
  password; file permissions are enforced as `0600` (directory `0700`) and the
  database is not encrypted at rest.
- Do not share a store between accounts or run two live clients on the same
  store/device at once.
- Do not copy a store just to create another device. Copying preserves the
  same Signal identity; back up consistently (including WAL sidecars) only
  while the client is stopped.
- All encrypted threads for an account share that account's store; there is no
  per-thread SQLite file.
- `e2ee=False` disables encrypted messaging and makes encrypted threads fail
  instead of falling back to plaintext.

See the full [E2EE device store guide](https://fbchat-muqit.readthedocs.io/en/latest/guides/e2ee-device-store.html)
for the schema, lifecycle and operational guidance.

Current limitations: encrypted group messaging and decrypted E2EE history are
not implemented. History requests return server-visible messages; encrypted
nickname/theme/quick-reaction *readback* raises
`E2EEThreadSettingsUnavailable` while changes arrive as live events or
admin-history entries.

## License

This project is distributed under a dual-license model:

- **BSD-3-Clause License**: parts of the code are reused and adapted from the
  original [fbchat](https://github.com/fbchat-dev/fbchat) library. See
  [LICENSE-BSD](./LICENSE-BSD.md).
- **GPL v3 License**: new contributions and modifications by Muhammad
  MuQiT/togashigreat are licensed under GPL v3.0. See [LICENSE](./LICENSE.md).

## Contact

- Facebook: <https://facebook.com/muqit.dev>
