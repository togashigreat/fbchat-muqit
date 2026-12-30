"""Automatic key and device lifecycle for a connected E2EE session.

This module is the **only** entry point an application needs for the device
lifecycle.  It runs the same sequence the Messenger client runs, so a caller
never has to remember which low-level operation to call or in what order.

The client's scheduler (``MAWTaskDefinitions``) defines seven recurring tasks;
the three that matter to an E2EE session are reproduced here:

=============  ===================  ===================================
Task           Schedule             What it does here
=============  ===================  ===================================
``rotateKey``  27 days              rotate the signed prekey, then publish
``deleteExpiredKeys``  7 days       expire prekey generations (60d, keep 2)
``generatePrekeys``  on start       count → decide → publish a batch
``notifyDeviceRegistration``  first run  notify recent peers once
=============  ===================  ===================================

Ordering on connect follows the client: keys are published *before* the active
IQ in the reference; here :meth:`DeviceLifecycle.on_connected` is called right
after ``activate()``, and it publishes before notifying.

**Failure policy.** Every step is independent and best-effort.  A failed
prekey upload must not drop the connection or stop the other steps, so
:meth:`on_connected` never raises: it returns a :class:`LifecycleReport`
describing what happened.  That mirrors the client, which logs and continues.

Nothing here is a public API decision for the caller: construct one
``DeviceLifecycle`` per connection, call ``on_connected()`` once, feed
``on_notification()`` from the receive loop, and optionally ``run()`` in the
background for the long-interval tasks.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field

from .device_sync import notify_after_registration
from .prekey.lifecycle import PreKeyManager
from .prekey.digest import needs_repair, request_and_compare
from .prekey.publication import sync_prekeys
from .prekey.rotation import ensure_signed_prekey, needs_signed_prekey_rotation
from .store.keystore import KeyStore
from .transport.node import JID

#: ``MAWTaskDefinitions``: ``rotateKey`` re-runs every 27 days.
ROTATION_INTERVAL_SECONDS = 27 * 24 * 60 * 60
#: ``MAWTaskDefinitions``: ``deleteExpiredKeys`` re-runs every 7 days.
CLEANUP_INTERVAL_SECONDS = 7 * 24 * 60 * 60
#: The reference runs ``generatePrekeys`` on start only, then event-driven.
STARTUP_PREKEY_SYNC = True


@dataclass(frozen=True, slots=True)
class DeviceLifecycleConfig:
    """Tuning for the automatic lifecycle.  Defaults match the client."""

    #: Replenish when the server holds fewer than this many one-time prekeys.
    prekey_low_water_mark: int = 5
    #: Batch size for a routine upload.
    prekey_batch_size: int = 50
    #: Notify recent participants once, on the first connection after start.
    notify_on_first_connect: bool = True
    #: Cap on peers notified in one pass (``maxUsersForNotifyDeviceChange``).
    max_notify_users: int = 25
    #: Per-step timeout; a step that exceeds it is reported, not fatal.
    step_timeout: float = 30.0


@dataclass(slots=True)
class LifecycleReport:
    """What one lifecycle pass did, including failures that were tolerated."""

    prekeys_before: int | None = None
    prekeys_published: int = 0
    prekeys_after: int | None = None
    signed_prekey_rotated: bool = False
    signed_prekey_id: int | None = None
    generations_expired: int = 0
    peers_notified: int = 0
    failures: list[str] = field(default_factory=list)

    def note(self, step: str, exc: BaseException) -> None:
        self.failures.append(f"{step}: {type(exc).__name__}")


class DeviceLifecycle:
    """Owns the recurring key/device work for one connection.

    ``request`` is the live request/response seam (``E2EEConnection.request``).
    ``peers`` supplies the participants to notify; it is a callable because the
    participant set changes over time and this library keeps no thread index.
    It may return an awaitable iterable, so a client can load recent
    participants only when the notification actually runs.
    """

    def __init__(
        self,
        request,
        store: KeyStore,
        *,
        peers: Callable[[], Iterable[JID] | Awaitable[Iterable[JID]]] | None = None,
        config: DeviceLifecycleConfig | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], int] | None = None,
    ) -> None:
        self._request = request
        self._store = store
        self._peers = peers
        self._config = config or DeviceLifecycleConfig()
        self._sleep = sleep
        self._now = now or (lambda: int(time.time()))
        self._manager = PreKeyManager(store)
        self._notified = False
        self._stopped = False
        self._rotated: tuple[bool, int | None] = (False, None)
        # Set when a rotation still needs to reach the server.  A rotation that
        # is not published leaves the server serving the old signed prekey while
        # the local store has moved on, and the next startup sees the new
        # created_at and would not rotate again — so the retry must be explicit.
        self._pending_publication = False
        self._task: asyncio.Task[None] | None = None

    # -- startup ---------------------------------------------------------------

    async def on_connected(self) -> LifecycleReport:
        """Run the startup sequence.  Never raises.

        Steps, in the client's order:

        1. rotate the signed prekey when it is due (``rotateKey``);
        2. publish one-time prekeys when the server is low (``generatePrekeys``);
        3. expire old prekey generations (``deleteExpiredKeys``);
        4. notify recent participants, once per process
           (``notifyDeviceRegistration``).

        Publishing happens after rotation so a fresh signed prekey is what
        peers receive.
        """
        report = LifecycleReport()
        # Per-pass state: a failed publish must not leak "rotated" into the next
        # pass's report.  Cross-pass memory lives in _pending_publication.
        self._rotated = (False, None)
        await self._step(report, "rotate_signed_prekey", self._rotate, report)
        # A rotated signed prekey MUST be published even when the one-time
        # prekey pool is healthy, or the server keeps serving the old one.
        await self._step(report, "publish_prekeys", self._publish, report,
                         force=report.signed_prekey_rotated or self._pending_publication)
        await self._step(report, "expire_generations", self._expire, report)
        await self._step(report, "notify_peers", self._notify, report)
        return report

    async def _rotate(self, report: LifecycleReport) -> None:
        before = await self._store.load_device()
        if before is None:
            return
        updated = await ensure_signed_prekey(self._store, now=self._now())
        if updated is not None and updated.signed_prekey_id != before.signed_prekey_id:
            # Report it here: a later failing step must not hide the rotation.
            report.signed_prekey_rotated = True
            report.signed_prekey_id = updated.signed_prekey_id
            self._rotated = (True, updated.signed_prekey_id)
            self._pending_publication = True

    async def _publish(self, report: LifecycleReport, *, force: bool = False) -> None:
        result = await sync_prekeys(
            self._request, self._store, self._manager,
            batch_size=self._config.prekey_batch_size,
            low_water_mark=self._config.prekey_low_water_mark,
            force=force,
        )
        # The upload was accepted, so any pending rotation has now been published.
        self._pending_publication = False
        report.prekeys_before = result.server_count_before
        report.prekeys_published = result.published
        report.prekeys_after = result.server_count_after
        if self._rotated[0]:
            report.signed_prekey_rotated = True
            report.signed_prekey_id = self._rotated[1]
        self._rotated = (False, None)

    async def _expire(self, report: LifecycleReport) -> None:
        report.generations_expired = await self._manager.clear_expired_generations(
            now=self._now()
        )

    async def _notify(self, report: LifecycleReport) -> None:
        if not self._config.notify_on_first_connect or self._notified:
            return
        if self._peers is None:
            return
        supplied = self._peers()
        if inspect.isawaitable(supplied):
            supplied = await supplied
        peers = tuple(supplied)[: self._config.max_notify_users]
        if not peers:
            return
        report.peers_notified = await notify_after_registration(self._request, peers)
        self._notified = True

    async def _step(
        self, report: LifecycleReport, name: str, fn, *args, **kwargs
    ) -> None:
        """Run one step under a timeout; record any failure and continue."""
        try:
            await asyncio.wait_for(
                fn(*args, **kwargs), timeout=self._config.step_timeout
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one failed step must not stop the rest
            report.note(name, exc)

    # -- event-driven ----------------------------------------------------------

    async def on_notification(self, notification) -> int:
        """React to an inbound notification; returns keys published.

        ``encrypt`` notifications drive this:

        - ``count`` — the server wants more one-time prekeys; answer with an
          upload (``WAHandleEncryptNotification``).
        - ``digest`` — request the server's digest, compare, and **only** repair
          on a comparison mismatch (``WARequestPreKeyDigest``).  A transport or
          server error is reported, never treated as a mismatch.
        """
        kind = getattr(notification, "encrypt_type", None)
        if kind == "digest":
            await self._check_digest()
            return 0
        if not getattr(notification, "needs_prekey_replenishment", False):
            return 0
        report = LifecycleReport()
        await self._step(report, "publish_prekeys", self._publish, report)
        return report.prekeys_published

    async def _check_digest(self) -> None:
        """Request the prekey digest and repair only on a real mismatch."""
        report = LifecycleReport()
        outcome: list[str] = []

        async def run() -> None:
            outcome.append(await request_and_compare(self._request, self._store))

        await self._step(report, "prekey_digest", run)
        if not outcome:
            # Request/parse failed: surfaced by _step, no repair.
            return
        if needs_repair(outcome[0]):
            # Evidence: the client repairs only on a comparison error.
            repair = LifecycleReport()
            await self._step(repair, "publish_prekeys", self._publish, repair, force=True)

    # -- background ------------------------------------------------------------

    async def run(self) -> None:
        """Long-interval tasks: rotation every 27 days, cleanup every 7 days.

        Both intervals are the client's.  Intended to run as a background task
        for the lifetime of a connection; call :meth:`stop` to end it.
        """
        next_rotation = self._now() + ROTATION_INTERVAL_SECONDS
        next_cleanup = self._now() + CLEANUP_INTERVAL_SECONDS
        while not self._stopped:
            await self._sleep(min(60, max(1, next_cleanup - self._now())))
            if self._stopped:
                return
            current = self._now()
            if current >= next_cleanup:
                report = LifecycleReport()
                await self._step(report, "expire_generations", self._expire, report)
                next_cleanup = current + CLEANUP_INTERVAL_SECONDS
            if current >= next_rotation:
                report = LifecycleReport()
                await self._step(report, "rotate_signed_prekey", self._rotate, report)
                await self._step(report, "publish_prekeys", self._publish, report,
                                 force=report.signed_prekey_rotated)
                next_rotation = current + ROTATION_INTERVAL_SECONDS

    def start(self) -> asyncio.Task[None]:
        """Start :meth:`run` as a background task."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run(), name="e2ee-device-lifecycle")
        return self._task

    async def stop(self) -> None:
        """Stop the background task and wait for it to finish."""
        self._stopped = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def is_rotation_due(self) -> bool:
        device = await self._store.load_device()
        return device is not None and needs_signed_prekey_rotation(device, now=self._now())


__all__ = [
    "CLEANUP_INTERVAL_SECONDS",
    "DeviceLifecycle",
    "DeviceLifecycleConfig",
    "LifecycleReport",
    "ROTATION_INTERVAL_SECONDS",
    "STARTUP_PREKEY_SYNC",
]
