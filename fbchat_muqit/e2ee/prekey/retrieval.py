"""Bridge from live prekey retrieval to the send path's bundle mapping.

This module is the production seam that was missing: it turns an authenticated
``connection.request`` into ``PreKeyResult`` and then into the
``Mapping[SignalAddress, PreKeyBundle]`` that
:class:`~fbchat_muqit.e2ee.send.E2EESender` already consumes.

It deliberately contains **no** protocol logic.  Request construction and
response parsing stay in :mod:`.protocol`; the Signal layer is untouched.
Nothing here reads or writes the KeyStore, caches anything, or retries.

Live evidence this seam is built against (2026-10-28): Messenger answered
``encrypt/get`` for this account's own device with

    <list><user jid="…@msgr"><registration/><type/><identity/><skey/></user></list>

i.e. identity + signed prekey and **no** ``<key>`` node.  The adapter therefore
must preserve ``bundle.prekey_id is None`` end to end.
"""
from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Protocol

from ..signal.keys import PreKeyBundle
from ..signal.protocol import SignalAddress
from ..transport.node import JID, Node
from .model import PreKeyResult
from .protocol import REFERENCE_SERVER_JID, retrieve_prekeys

#: Response deadline for one retrieval IQ.
#:
#: Chosen from existing project convention rather than invented: the E2EE
#: runtime already bounds a single request/response exchange at 10 s
#: (``connection.activate(active_iq_timeout=10.0)`` and
#: ``KeepaliveConfig.response_timeout=10.0``).  A prekey lookup is the same
#: kind of exchange, so it uses the same value.
DEFAULT_RETRIEVAL_TIMEOUT = 10.0

#: Prefix for the per-call IQ id.  The id must be supplied by the caller
#: (``retrieve_prekeys`` requires one) and must not collide with the
#: coordinator's own ``coordinator-N`` sequence.
_IQ_ID_PREFIX = "prekey-retrieval-"


class RequestSeam(Protocol):
    """The narrow request capability this adapter needs.

    Satisfied by :meth:`fbchat_muqit.e2ee.connection.E2EEConnection.request`.
    """

    async def __call__(self, node: Node, *, timeout: float | None = None) -> Node: ...


def _positive_timeout(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
    )


def new_retrieval_iq_id() -> str:
    """A collision-resistant IQ id for one retrieval call."""
    return f"{_IQ_ID_PREFIX}{uuid.uuid4().hex}"


async def retrieve_device_bundles(
    request: RequestSeam,
    jids: Iterable[JID],
    *,
    to: JID = REFERENCE_SERVER_JID,
    timeout: float = DEFAULT_RETRIEVAL_TIMEOUT,
) -> PreKeyResult:
    """Retrieve prekey bundles for ``jids`` in one ``encrypt/get`` IQ.

    ``request`` is wrapped so the underlying transport call always receives an
    explicit ``timeout`` — ``retrieve_prekeys`` itself supplies none, so
    passing ``connection.request`` bare would wait unbounded.

    Transport failures, timeouts, and whole-IQ parse errors propagate
    unchanged; they are never converted into per-device results here.

    Returns an empty :class:`PreKeyResult` when ``jids`` is empty (no request
    is made).  Per-device problems are reported through the result's
    ``failures`` tuple by the existing parser.
    """
    values = tuple(jids)
    if not values:
        return PreKeyResult((), ())
    if not _positive_timeout(timeout):
        raise ValueError("timeout must be finite and positive")

    async def fetch(node: Node) -> Node:
        return await request(node, timeout=timeout)

    return await retrieve_prekeys(
        values, iq_id=new_retrieval_iq_id(), fetch=fetch, to=to
    )


def bundles_by_address(result: PreKeyResult) -> dict[SignalAddress, PreKeyBundle]:
    """Convert successful results into the mapping ``E2EESender.send`` expects.

    Keys come from :func:`fbchat_muqit.e2ee.send.signal_address_for_jid`, not
    from ``success.address``: the send path derives addresses through that
    helper, which folds ``jid.agent`` into the address name.  Using
    ``success.address`` would silently mismatch for agent-bearing JIDs and
    surface as "missing prekey bundle".

    Failed devices are simply absent — the caller's existing behaviour
    (all-or-nothing send) then applies unchanged.  Bundles are passed through
    untouched, so ``prekey_id=None`` survives.
    """
    # Imported here rather than at module scope: this module is re-exported by
    # ``prekey/__init__``, and ``send`` pulls in the protobuf application
    # layer, which we do not want to require for pure-protocol callers.
    from ..send import signal_address_for_jid

    return {
        signal_address_for_jid(success.jid): success.bundle
        for success in result.successes
    }


__all__ = [
    "DEFAULT_RETRIEVAL_TIMEOUT",
    "RequestSeam",
    "bundles_by_address",
    "new_retrieval_iq_id",
    "retrieve_device_bundles",
]
