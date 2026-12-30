# fbchat-muqit 1.2.3

This release introduces end-to-end encrypted (E2EE) one-to-one Messenger support alongside the ordinary Messenger API, unifies the client interface, and refreshes the documentation and dependencies.

## Highlights

- **E2EE one-to-one Messenger support** — encrypted threads now work through the same `Client` and message models as ordinary conversations.
- **Composed public API** — `Client` now exposes `client.messenger`, `client.facebook`, and `client.events` instead of root-level feature methods.
- **Unified message and event models** — ordinary and encrypted messages, media, reactions, receipts, typing, and thread actions use canonical models with an `is_e2ee` flag.
- **Expanded media and actions** — replies, mentions, link previews, images, video, GIFs, audio, documents, stickers, contact cards, grouped media with paired captions, reactions, edits, unsends, typing, receipts, and pins are supported through `client.messenger`.
- **Sticker pack catalog lookup** — `client.messenger.fetch_sticker_pack(pack_id)` returns pack metadata and sticker image URLs/frame details through the `StickerPack` and `Sticker` models.
- **Contact presence** — presence is delivered through the contact-presence stream and available via `EventType.CONTACT_PRESENCE`, `set_availability()`, and snapshot read helpers.
- **Documentation overhaul** — new quick-start patterns, examples, API reference pages, and an E2EE device-store guide covering the SQLite database, schema, security, and backups.

## E2EE support

- Managed Noise/Signal session lifecycle opened automatically for encrypted threads.
- Per-account/device SQLite key store with explicit schema migrations, secure file permissions, prekey publication/cleanup, signed-prekey rotation, and device registration notifications.
- Encrypted text, replies, mentions, forwards, link previews (`is_url=True` and `send_link_share`), images, videos, GIFs, audio, documents, stickers, contact cards, and grouped media.
- Receiver-fetch E2EE stickers decode into `StickerAttachment` metadata with `receiver_fetch_id`, MIME type, and dimensions.
- Encrypted media download and verification through `client.messenger.download_media(message)`.
- Encrypted reactions, edits, unsends, typing/chatstate, read receipts, pins, and thread setting updates.
- Device-list synchronization, retry receipts, inbound admin-message merging, and manual encrypted-thread provisioning through `provision_e2ee_thread()`.
- Explicit enrollment via `e2ee=True` or `E2EESessionConfig`; default discovery reuses an existing store without re-registering.
- Platform-specific installation guidance for the native `xeddsa`/`libxeddsa` dependency.

## Fixes and reliability

- Improved client lifecycle handling with safe repeated connect/close calls, resource cleanup, reconnect supervision, and pending-request cleanup.
- Enforced one live E2EE session per account per process and cleaned up encrypted resources on shutdown.
- Corrected encrypted and ordinary media payload formatting, including paired caption actions and contact-card metadata.
- Added bounded event deduplication and safer event dispatch for ordinary and encrypted streams.
- Updated runtime dependencies: added `cryptography` and `xeddsa`; removed unused `aenum` and `filetype`; retained `brotli` for compressed HTTP responses.

## Breaking changes and migration from 1.2.2

- Replace root-level calls such as `client.send_message(...)`, `client.react(...)`, and `client.publish_post(...)` with `client.messenger.*` and `client.facebook.*`.
- Replace `@client.event` and `@client.message_handler` with `@client.events.event(...)` and `@client.events.message_handler`.
- Use the canonical top-level models from `fbchat_muqit`; the former separate E2EE model package has been removed.
- Encrypted messages and events now use the ordinary event types with `is_e2ee=True`. `EventType.E2EE_MESSAGE` was removed; `EventType.E2EE_EVENT` is reserved for E2EE-only outcomes such as decrypt failures.

## Known limitations

- Decrypted E2EE history is not available; history requests return server-visible content, including admin entries.
- Receiver-fetch E2EE stickers expose metadata only (`receiver_fetch_id`, MIME type, dimensions); resolving their CDN preview requires the ACS/OHTTP path and is not implemented, so `download_media` cannot fetch them as a `MediaDescriptor` blob.
- Encrypted nickname/theme/quick-reaction readback is unavailable and raises `E2EEThreadSettingsUnavailable`; changes arrive as live events or admin history entries.
- Ordinary Messenger message editing is not implemented.
