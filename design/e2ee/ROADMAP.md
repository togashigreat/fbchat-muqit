# fbchat-muqit E2EE Implementation Roadmap

**Document status:** canonical repository-local planning state
**Last updated:** 2026-09-25
**Runtime target:** Python-native fbchat-muqit integration; Go is not a runtime dependency.

This document is the source of truth for E2EE implementation scope, dependency order, validation boundaries, and milestone selection. It records only implementation evidence established in the repository, completed offline tests, and explicitly identified external/reference investigations.

## 1. Project Goal

Build a Python-native Messenger end-to-end encryption implementation integrated into fbchat-muqit. The final system must support device identity and registration, remote device discovery, Signal sessions, encrypted application payloads, E2EE transport, provisioning, receive/send flows, persistence, lifecycle behavior, and one-account `Client` integration.

The implementation must not require a Go runtime, subprocess, or Go package at runtime. Go/whatsmeow may be used as a read-only protocol/reference source or for separately reported experiments.

## 2. Architectural Principles

These invariants apply to all future milestones:

- The runtime is Python-native; Go is not a runtime dependency.
- One `Client` represents one account.
- There is no `ClientManager` architecture.
- `E2EEService` is the public E2EE boundary.
- The Signal layer remains pure and I/O-free.
- E2EE key/session state belongs in the dedicated E2EE `KeyStore`.
- E2EE `KeyStore` state is separate from cookie-based `SessionStorage`.
- Regular Messenger transport and E2EE transport are independent subsystems.
- E2EE receive must not require regular Messenger transport readiness.
- Send-side E2EE thread provisioning reuses the existing MQTT `/ls_req` → `/ls_resp` RPC.
- Provisioning uses `CreateWhatsAppThreadTask` label **388**, followed by `CreateThreadTask` label **209**.
- Do not introduce a second provisioning-only Lightspeed WebSocket.
- Do not implement omnistore/db-1 replication merely to provide E2EE.
- One-to-one E2EE must be complete before group E2EE/Sender Keys.
- Core messaging must be complete before media encryption.
- Offline lower layers must be stable before live account integration.
- External fbchat-v2/whatsmeow live success is not fbchat-muqit validation.
- Generated protobuf bindings are schema material, not proof of a completed application codec.

## 3. Final Architecture

```text
Client (one account)
├── regular Messenger transport
│   └── existing MQTT/WebSocket implementation
└── E2EEService (public E2EE boundary)
    ├── explicit E2EE state, lifecycle, recovery, and identity-change policy
    ├── identity and registration
    │   ├── device identity
    │   ├── ICDC
    │   ├── registration payloads
    │   ├── CAT/bootstrap adapter
    │   └── live registration workflow
    ├── directory and prekeys
    │   ├── device directory
    │   ├── device-list cache
    │   ├── prekey retrieval
    │   └── fanout planning
    ├── pure Signal subsystem
    │   ├── X3DH
    │   ├── Double Ratchet
    │   └── Signal wire records
    ├── dedicated E2EE KeyStore
    │   ├── devices, identities, prekeys, sessions
    │   ├── trust state
    │   └── recipient-device cache
    ├── application codecs
    │   ├── ClientPayload
    │   ├── Armadillo envelope
    │   ├── Armadillo/XMA codecs
    │   ├── message protobuf adapters
    │   └── Messenger message-model adapters
    ├── provisioning
    │   └── existing MQTT /ls_req → /ls_resp
    │       ├── CreateWhatsAppThreadTask (388)
    │       └── CreateThreadTask (209)
    └── E2EE Noise WebSocket transport
        ├── Noise XX handshake
        ├── WACert verification
        ├── post-handshake encrypted framing
        └── encrypted receive/send bytes
```

The ordinary Messenger transport is not a prerequisite for E2EE receive readiness. Provisioning may call the existing MQTT RPC, but that reuse does not turn regular transport into the E2EE receive transport.

## 4. Dependency Graph

### Completed lower-layer graph

```text
Curve/X25519/XEdDSA/HKDF/cipher primitives
├── Signal wire records
├── X3DH
└── Double Ratchet
    └── Signal sessions

Signal/device primitives
└── KeyStore records and persistence

Signal/device primitives
└── device identity
    └── ICDC
        └── offline registration builders

waBinary node/token codec
└── existing Messenger RPC-compatible node representation

Noise primitives
└── Noise XX
    ├── WACert verification
    └── post-handshake encrypted framing
```

### Remaining dependency graph

```text
Generated Armadillo protobuf schemas
└── schema adapters and deterministic fixtures
    └── ClientPayload wire contract
        └── Armadillo envelope codec
            ├── Armadillo/XMA codecs
            ├── E2EE message protobuf adapters
            └── Messenger message-model adapters

Noise + WACert + framing
└── E2EE Noise WebSocket transport

Identity/registration builders + auth integration
├── CAT/bootstrap adapter
└── live device registration
    └── persisted registered-device state

Directory protocol + KeyStore + Signal sessions
└── device directory and prekey retrieval/fanout

Existing MQTT /ls_req → /ls_resp
└── E2EE thread provisioning
    ├── CreateWhatsAppThreadTask (388)
    └── CreateThreadTask (209)

ClientPayload + Armadillo/application codecs
+ directory/prekeys
+ Signal sessions
+ KeyStore
+ E2EE Noise WebSocket transport
└── E2EE receive
    └── E2EE send
        └── functional E2EEService
            ├── lifecycle/recovery/identity-change handling
            └── Client integration
```

Codec work does not require directory discovery and can be deterministic/offline. Directory and prekey discovery are required before remote Signal-session establishment. `ClientPayload` is the outer application boundary; the offline Armadillo/XMA codec now completes the next application-layer boundary. Live integration remains later work. Receive precedes send because receive establishes decryption, persistence, ratchet advancement, and identity-change behavior needed by send. Client integration is last among the core one-to-one path.

## 5. Milestone Status

Status labels are authoritative: `COMPLETE`, `PARTIAL`, `NOT STARTED`, `EXPERIMENTAL ONLY`, `DEFERRED`, and `BLOCKED`.

### Offline foundation

- [x] **COMPLETE — Signal primitives.** `fbchat_muqit/e2ee/signal/` implements Curve25519/X25519, XEdDSA, HKDF-SHA256, AES-CBC/PKCS#7, and related validation; curve and cipher tests pass.
- [x] **COMPLETE — Signal session / Double Ratchet.** X3DH, session builders, ratchet state, encrypt/decrypt behavior, and persistence structures are implemented and covered by deterministic tests.
- [x] **COMPLETE — Signal wire serialization.** Signal and prekey message records have strict serialization/parsing tests.
- [x] **COMPLETE — Deterministic Signal vectors.** Suites A–E contain 43 deterministic vectors; all 43 pass through the entropy-replay harness.
- [x] **COMPLETE — KeyStore.** Protocol, memory/SQLite stores, records, migrations, restart behavior, and atomic prekey operations are implemented; prior verification result was 152/152. Prekeys are marked uploaded rather than deleted.
- [x] **COMPLETE — Device identity.** Device identity, registration ID, Signal identity keys, signed prekey, and Noise key generation are implemented.
- [x] **COMPLETE — ICDC.** ICDC construction and signing are implemented with deterministic tests.
- [x] **COMPLETE — Registration builders.** Offline registration payload builders and strict synthetic response parsers are implemented; this is not live registration.
- [x] **COMPLETE — waBinary.** Node/JID/token/packed-string/bytes codec and strict parsing are implemented and tested.
- [x] **COMPLETE — Noise primitives.** Offline Noise hashing, HKDF, DH, encryption/decryption, nonce, and split behavior are implemented.
- [x] **COMPLETE — Noise XX handshake.** Offline client/server XX flow, authenticated finish boundary, and certificate gate are implemented and tested.
- [x] **COMPLETE — WACert.** Pinned-root chain verification, raw-details signatures, issuer serials, key lengths, validity windows, and exact decrypted server static-key checks are implemented and tested. XEdDSA verification has independent 8/8 validation.
- [x] **COMPLETE — Encrypted post-handshake framing.** Directional AES-GCM/no-AAD framing, strict three-byte length prefixes, nonce/counter semantics, and socket-free duplex are implemented and tested.

### Application and integration work

- [x] **COMPLETE — Messenger ClientPayload.** Deterministic offline protobuf construction/parsing is implemented with the exact Messenger outer/UserAgent contract, proto2 presence rules, strict forbidden/unknown-field rejection, and opaque CAT handling.
- [x] **COMPLETE — Armadillo envelope.** The offline envelope codec supports the investigated XMA extended-content application path with deterministic serialization, proto2 presence preservation, strict oneof/recognized-field validation, and malformed-input rejection; live integration is intentionally outside this milestone.
- [x] **COMPLETE — Armadillo/XMA application codecs.** Package-relative generated bindings and a narrow evidence-based semantic adapter for `ExtendedContentMessage`, nested `SubProtocol`, and CTA values are implemented with deterministic fixtures and strict type, enum, UTF-8, range, and repeated-field validation. Generated variants outside the established Messenger E2EE application path, including encrypted-backup and future-proof variants, remain unsupported semantic adapters.
- [x] **COMPLETE — E2EE message protobuf adapters.** The offline adapter supports the established `MessageApplication → payload.subProtocol → consumerMessage → WACommon.SubProtocol` composition, preserves `payload`/`version` proto2 presence and opaque serialized `ConsumerApplication` bytes, uses deterministic serialization, and rejects recognized unsupported branches, metadata, future-proof behavior, malformed input, and invalid semantic values. The installed protobuf runtime preserves arbitrary unknown fields and lacks reliable inspection/removal APIs, so arbitrary unknown-field rejection is not claimed.
- [x] **COMPLETE — Narrow offline Device directory.** Confirmed `fbid:devices` request construction, ordered response observations, opaque `dhash`, positive in-memory caching, explicit refresh/clear behavior, and empty-result re-request behavior are implemented and tested. This does not claim live discovery, persistence, identity/trust processing, prekeys, or downstream integration.
- [x] **COMPLETE — Offline Prekey retrieval/fanout.** The `encrypt` IQ request builder, direct/nested response parser, per-device success/failure results, `PreKeyBundle` adaptation, raw identity-key serialization, direct Messenger JID-to-`SignalAddress` mapping, and deterministic injected retrieval seam are implemented and tested. This is Python-native offline behavior only; no live Messenger interoperability, remote prekey persistence/cache, trust policy, ICDC integration, LID/PN reconciliation, or message send/receive integration is claimed.
- [ ] **NOT STARTED — E2EE Noise WebSocket transport.** Offline Noise/framing exists; no live E2EE WebSocket connection exists.
- [ ] **EXPERIMENTAL ONLY — CAT acquisition/bootstrap.** CAT is represented opaquely and external investigation exists; native acquisition is absent.
- [ ] **EXPERIMENTAL ONLY — Live device registration.** Offline builders exist and external live registration evidence exists; fbchat-muqit live registration does not.
- [ ] **EXPERIMENTAL ONLY — E2EE thread provisioning.** External protocol evidence identifies task 388 then 209; fbchat-muqit provisioning is absent.
- [ ] **EXPERIMENTAL ONLY — E2EE receive path.** External receive/decryption evidence exists; fbchat-muqit receive does not.
- [ ] **EXPERIMENTAL ONLY — E2EE send path.** External send evidence exists; fbchat-muqit send does not.
- [ ] **NOT STARTED — Message model integration.** Existing Messenger models are not connected to E2EE application payloads.
- [ ] **NOT STARTED — E2EEService.** No public E2EE service boundary is implemented.
- [ ] **NOT STARTED — Client integration.** No one-account E2EE integration exists in `Client`.
- [ ] **NOT STARTED — E2EE lifecycle events.** No E2EE lifecycle event contract exists.
- [ ] **NOT STARTED — Identity-change handling.** No integrated remote-identity-change policy exists.
- [ ] **NOT STARTED — Integrated session recovery.** Store restart tests exist, but no service-level recovery workflow exists.
- [ ] **DEFERRED — Media encryption.** Wait until core one-to-one messaging works.
- [ ] **DEFERRED — Group E2EE / Sender Keys.** Wait until one-to-one E2EE is complete; only storage direction/schema placeholders exist.

## 6. Validation Matrix

Validation categories are intentionally separate:

1. **Python-native tests:** direct implementation tests executed against fbchat-muqit code.
2. **Deterministic/reference vectors:** fixed fixtures and protocol-compatible vectors.
3. **Go/whatsmeow reference evidence:** source inspection or separate reference experiments.
4. **External fbchat-v2 live evidence:** live registration, connection, receive, send, provisioning, or persistence observed through another implementation.
5. **Actual fbchat-muqit live validation:** live Messenger behavior exercised through this repository; none has been established for the E2EE stack.

| Component | Python-native tests | Deterministic/reference vectors | Go/whatsmeow reference | External fbchat-v2 live evidence | fbchat-muqit live validation |
|---|---|---|---|---|---|
| Signal primitives/session/wire | Pass | Suites A–E; 43 vectors | Reference-compatible behavior | None required | None |
| KeyStore | Pass; 152/152 prior checks | Store fixtures/restart cases | Storage semantics reviewed | Persisted E2EE state observed externally | None |
| Device identity/ICDC/registration builders | Pass | Deterministic builders and synthetic responses | Fields/encodings compared with Go reference | Registration succeeded externally | None |
| waBinary | Pass | Codec fixtures | Token/node behavior compared | None | None |
| Noise/Noise XX/WACert | Pass | Deterministic handshake/certificate fixtures | Pinned source behavior reviewed | Connection evidence externally | None |
| Encrypted framing | Pass | Exact nonce and AES-GCM frame vectors | Socket/counter behavior source-reviewed | Transport evidence externally | None |
| ClientPayload/Armadillo/application codecs | ClientPayload and Armadillo/XMA: pass; deterministic focused cases | ClientPayload exact fixture plus Armadillo/XMA exact fixture, deterministic round-trips, presence and malformed-input coverage | Generated schema and investigated application-path field contract reviewed | Application handling observed externally | None |
| Directory/prekeys | Prekey focused: 5 passed; full repository: 189 passed | Deterministic offline request/response and fanout fixtures | Request/field behavior compared with whatsmeow reference | None for fbchat-muqit | None; no live Messenger interoperability claimed |
| CAT/bootstrap/registration | Offline builders only | Synthetic requests | Reference investigation | Live success externally | None |
| Provisioning | None | Task labels and protocol notes | Existing MQTT RPC/reference | External task sequence success | None |
| Receive/send | None | None | External protocol behavior | External receive/decryption and send success | None |
| Service/Client/lifecycle | None | None | Architecture only | Equivalent external behavior | None |
| Media/groups | None | None | Protocol knowledge only | External behavior only | None |

The overall offline regression baseline after framing is **169 passed**. This confirms the local test suite at that point; it does not establish live Messenger interoperability.

## 7. Completed Milestones

### Signal foundation

- **Location:** `fbchat_muqit/e2ee/signal/`
- **Evidence:** primitives, X3DH, Double Ratchet, records, sessions, and vector tests.
- **Tests:** Signal vector/property/record/wire/X3DH test modules; 43 deterministic vectors pass.
- **Protocol decisions:** pure Python; deterministic entropy replay; no runtime Go.
- **Deviation:** Group Sender Keys are not included.
- **Unresolved:** none recorded for the completed one-to-one offline vectors.

### KeyStore foundation

- **Location:** `fbchat_muqit/e2ee/store/`
- **Evidence:** protocol, memory/SQLite stores, schema, records, migration/restart tests.
- **Tests:** store protocol, SQLite, restart, and prekey atomicity tests; prior result 152/152.
- **Protocol decisions:** taking prekeys marks them uploaded rather than deleting them; E2EE state is separate from cookie sessions.
- **Deviation:** Sender Key behavior is not implemented.
- **Unresolved:** service-level recovery and remote integration remain future work.

### Identity/ICDC/registration foundation

- **Location:** `fbchat_muqit/e2ee/identity/`
- **Evidence:** device generation, ICDC, registration builders, synthetic parsers, offline guide.
- **Tests:** `tests/identity/test_identity.py` and deterministic fixtures.
- **Protocol decisions:** CAT is opaque; no cookies, account state, HTTP, or device-state files are read.
- **Deviation:** this milestone stops before live CAT/bootstrap and registration.
- **Unresolved:** re-registration sequence-number semantics from the Go reference.

### waBinary foundation

- **Location:** `fbchat_muqit/e2ee/transport/{node,codec,tokens}.py`
- **Evidence:** strict node/token codec and tests.
- **Tests:** `tests/transport_test_codec.py`.
- **Protocol decisions:** transport node encoding is kept separate from Armadillo application envelopes.
- **Deviation:** no application payload codec was implied by this layer.
- **Unresolved:** none recorded for the completed offline codec.

### Noise and WACert foundation

- **Location:** `fbchat_muqit/e2ee/transport/{noise,noise_xx,cert}.py`; generated WACert schema under `armadillo/proto/waCert/`.
- **Evidence:** offline XX sequence, pinned-root certificate chain verification, exact raw-details signatures, and Noise gate ordering.
- **Tests:** `tests/transport_test_noise.py` and `tests/transport_test_cert.py`.
- **Protocol decisions:** verify the decrypted certificate before encrypting/mixing client static; use exact server static key; stop at authenticated finish.
- **Deviation:** no live connection or WebSocket implementation.
- **Unresolved:** live native integration remains absent.

### Post-handshake framing

- **Location:** `fbchat_muqit/e2ee/transport/framing.py`; exports in `transport/__init__.py`.
- **Evidence:** directional state from `NoiseState.split()`, AES-GCM without AAD, IV `0x00*8 || uint32_be(counter)`, strict three-byte frame lengths, independent counters, in-memory duplex.
- **Tests:** `tests/transport_test_framing.py`; exact ciphertext vectors, empty plaintext, boundaries, tampering, replay, counter exhaustion, and counter-consumption semantics.
- **Protocol decisions:** client uses `(split[0], split[1])` for write/read; server reverses; failed reads consume counters; failed writes do not.
- **Deviation:** no live WebSocket or application integration.
- **Unresolved:** Go cross-language frame generation/comparison was not performed; behavior is source-confirmed and Python-deterministically tested.

### Offline Messenger ClientPayload

- **Location:** `fbchat_muqit/e2ee/client_payload.py`; generated schema reused from `fbchat_muqit/e2ee/armadillo/proto/waWa6/`.
- **Evidence:** exact deterministic outer `ClientPayload` and nested `UserAgent` contract, including required proto2 presence for `passive=false`, `appVersion.secondary=0`, empty `osVersion`/`osBuildNumber`, and `pull=true`; forbidden recognized fields and unknown fields are rejected at outer, UserAgent, and AppVersion levels.
- **Tests:** `tests/transport_test_client_payload.py`; 33 focused cases. The canonical synthetic fixture is 94 bytes and contains locale wire segments `5a02656e` and `6202656e`; independent parse verification decodes both locale values as `en`.
- **Protocol decisions:** deterministic protobuf serialization only; CAT is copied as opaque bytes; Facebook user IDs are decimal uint64 values and device is uint32; browser user-agent bytes must be valid UTF-8.
- **Historical boundary:** this earlier milestone stopped at the plain Messenger protobuf; Armadillo/XMA codecs were completed separately afterward. It did not implement live transport or integration.
- **Unresolved:** no cross-language byte comparison was performed; the contract is based on the existing generated schema and exact deterministic Python fixture.

## 8. Known Deviations and Unresolved Questions

Only the following currently recorded issues/questions are carried forward:

- Go cross-language framing vector generation/comparison was not performed. The framing behavior is source-confirmed from the pinned reference and covered by deterministic Python vectors, but no independently generated Go byte comparison is claimed.
- Native CAT acquisition/bootstrap in fbchat-muqit is not implemented.
- Registration re-registration sequence-number semantics remain unresolved from the Go reference investigation.
- Offline registration documentation explicitly stops before HTTP registration, Noise live integration, Armadillo transport, and Client/E2EEService integration.
- The package-level `fbchat_muqit/e2ee/__init__.py` description is stale relative to the now-present identity, store, transport, and protobuf modules; this is documentation debt, not an implementation milestone.
- No actual fbchat-muqit live E2EE validation has been established.

External live evidence for registration, connection, receive/decryption, send, provisioning, and persisted device state must remain labeled external and must not be promoted to fbchat-muqit status.

## 9. Historical Architectural Decisions

- `ClientManager` was removed; do not reintroduce multi-account orchestration into the E2EE architecture.
- Useful PR #41 fixes and per-client isolation behavior were preserved while manager-specific code was removed.
- One `Client` remains the account boundary.
- Existing MQTT `/ls_req` → `/ls_resp` is reused for provisioning; do not create a provisioning-only WebSocket.
- `CreateWhatsAppThreadTask` label 388 is followed by `CreateThreadTask` label 209.
- Do not add omnistore/db-1 replication merely for E2EE.
- Do not add a runtime Go dependency.
- Keep regular Messenger and E2EE transports independent.
- Keep Signal pure and I/O-free.
- Keep E2EE KeyStore separate from cookie SessionStorage.
- Do not treat generated protobufs as completed codecs.
- Do not implement group Sender Keys before one-to-one E2EE.
- Do not implement media before core messaging.
- Do not begin live integration before the offline application and transport dependencies are stable.

## 10. Current Milestone

**COMPLETE — Offline Prekey retrieval/fanout**

The confirmed Messenger `encrypt` flow is represented offline with ordered request construction, direct and nested `<keys>` response parsing, strict key-width validation, retained per-device successes and failures, `PreKeyBundle` adaptation, raw 32-byte identity-key serialization through `curve.serialize_public()`, direct Messenger JID-to-`SignalAddress` mapping, and deterministic fanout through an injected synchronous/asynchronous fetch seam. The implementation is transient and Python-native; it performs no live network or account access.

Completion verification: the focused prekey suite passed 5 tests; the full repository discovery suite passed 189 tests; and `git diff --check` reported no whitespace errors. The milestone does not claim remote prekey persistence/cache, trust policy, ICDC integration, LID/PN reconciliation, notification handling, E2EEService or Client integration, message send/receive integration, or live Messenger interoperability.

## 11. Next Milestone

**E2EE Noise WebSocket transport**

This is the single next milestone after the completed offline Prekey retrieval/fanout milestone. It is not started here. Work must stop before live discovery or registration, provisioning, receive/send behavior, E2EEService, Client integration, media, group E2EE, and message-model integration.

## 12. Milestone Completion Protocol

For every future milestone:

1. Read `design/e2ee/ROADMAP.md` before starting.
2. Confirm that all prerequisites are satisfied.
3. Implement only the current milestone.
4. Run focused tests.
5. Run affected regression tests.
6. Run the full regression suite when appropriate.
7. Audit the diff for scope, architecture, secrets, and prohibited integration.
8. Update this roadmap.
9. Record deviations and unresolved questions without inventing status.
10. Mark the milestone `COMPLETE` only when its completion criteria are satisfied.
11. Set exactly one next milestone and, when known, the milestone immediately after it.
12. Stop. Do not begin the next milestone in the same authorization.

A milestone is not complete merely because generated schemas, helper functions, external live behavior, or reference code exists.

## 13. Change Log

### 2026-09-24 — Messenger ClientPayload completion

- Completed the offline deterministic Messenger ClientPayload codec in `fbchat_muqit/e2ee/client_payload.py` and its 33-case focused test module.
- Verified the 94-byte canonical fixture, locale wire segments/decoded values, proto2 presence and omission rules, malformed/truncated input, forbidden recognized fields, and canonically positioned unknown fields.
- Recorded regression results precisely: 169 default-discovery tests, 221 affected E2EE tests, and 259 tests in the explicit complete invocation that includes all `transport_test_*.py` modules.
- Kept CAT opaque and stopped before live transport, provisioning, receive/send, E2EEService, and Client integration; no fbchat-muqit live E2EE validation is claimed. Armadillo/XMA codecs were implemented in the subsequent offline milestone.
- Set the next milestone to **Offline Armadillo envelope and XMA/application codec layer**.

### 2026-09-25 — Armadillo/XMA offline codec completion

- Completed the offline Armadillo envelope and evidence-based XMA/application codec layer with package-relative generated imports, deterministic fixtures, proto2 presence preservation, and strict malformed-input coverage.
- Kept encrypted-backup and future-proof generated variants outside the semantic adapter because they are not established as part of the Messenger E2EE message path implemented here.
- Verified 18 focused Armadillo tests, 108 affected regression tests, and 169 complete repository tests; no live integration, provisioning, receive/send, E2EEService, or Client integration is claimed.
- Set the next milestone to **E2EE message protobuf adapters**.


### 2026-09-25 — Narrow offline Device directory completion

- Completed the evidence-backed offline `fbid:devices` result/cache layer with deterministic 15-user request chunking, strict response parsing, ordered duplicate-preserving device observations, opaque `dhash`, and exact typed-JID cache keys.
- Empty per-user results remain observable but do not satisfy positive lookup; explicit refresh and owner/global clear behavior are covered through an injected async fetch seam.
- Verified 15 focused directory tests, 137 affected offline transport/store/Signal tests, 184 full repository tests, and a clean `git diff --check`.
- Kept persistence, identity/trust, ICDC, Signal sessions, prekeys, notification reconciliation, LID/PN normalization, live transport, and client integration outside scope; no live Messenger interoperability is claimed.
- Set exactly one next milestone: **Prekey retrieval/fanout**.

### 2026-09-25 — E2EE message protobuf adapter completion

- Completed the offline, evidence-based adapter for `MessageApplication → payload.subProtocol → consumerMessage → WACommon.SubProtocol`, preserving proto2 presence and opaque `ConsumerApplication` payload bytes with deterministic serialization.
- Kept metadata, future-proof behavior, other generated branches, transport semantics, and inner `ConsumerApplication` variants outside this milestone; arbitrary unknown-field rejection is not claimed because the installed protobuf runtime preserves unknown fields without reliable inspection/removal APIs.
- Verified 31 focused message-adapter tests, 139 affected offline E2EE/transport tests, 169 default-discovery tests, and 139 tests in the explicit `transport_test_*.py` suite; no live integration, provisioning, receive/send, E2EEService, or Client integration is claimed.
- Set the next milestone to **Device directory**.

### 2026-09-24 — Initial canonical roadmap

- Recorded the completed offline foundation: Signal primitives, sessions/Double Ratchet, wire serialization, deterministic vectors, KeyStore, device identity, ICDC, registration builders, waBinary, Noise, Noise XX, WACert, and encrypted framing.
- Recorded the framing completion and its exact directional AES-GCM/counter behavior.
- Recorded the full offline regression baseline: **169 passed**.
- Recorded that external registration, connection, receive/decryption, send, provisioning, and persisted-device-state evidence is not fbchat-muqit validation.
- Recorded the architecture invariants and dependency order.
- Created this repository-local roadmap as the canonical planning state.
- Set the next milestone to **Offline Messenger ClientPayload wire codec**.
