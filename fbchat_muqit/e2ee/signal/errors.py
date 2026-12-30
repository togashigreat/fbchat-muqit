"""Exception types for the pure-Python Signal implementation.

Error *messages* deliberately reproduce the reference implementation's wording
where the P0 vector suite records it (notably :class:`OldCounterError`), so
failures can be matched across implementations.
"""

from __future__ import annotations


class SignalError(Exception):
    """Base class for all Signal protocol errors."""


class InvalidKeyError(SignalError):
    """A key could not be parsed (wrong length or unknown type byte)."""


class InvalidMessageError(SignalError):
    """A wire message is structurally incomplete."""


class OldMessageVersionError(InvalidMessageError):
    """Message version is too old to handle (<= 1)."""


class UnknownMessageVersionError(InvalidMessageError):
    """Message version is newer than the current version."""


class InvalidSignatureError(SignalError):
    """A signed prekey signature failed verification."""


class InvalidMacError(SignalError):
    """Message MAC verification failed."""


class OldCounterError(SignalError):
    """Message counter is older than the current receiver chain position."""

    def __init__(
        self, chain_index: int, counter: int, prefix: str = ""
    ) -> None:
        # Same text as the reference's message-key lookup (the caller in
        # session.py adds its "failed to get or create message keys: " wrap
        # as `prefix`).
        super().__init__(
            f"{prefix}received message with old counter "
            f"(index: {chain_index}, count: {counter})"
        )
        self.chain_index = chain_index
        self.counter = counter


class WrongMessageVersionError(SignalError):
    """Message version does not match the session version."""


class NoValidSessionsError(SignalError):
    """No session state (current or archived) could decrypt the message."""


class TooFarIntoFutureError(SignalError):
    """Message counter skips too far ahead (beyond MAX_SKIP)."""


class NoSessionError(SignalError):
    """No session exists for the given address."""


class UninitializedSessionError(SignalError):
    """Session state has no sending chain yet."""


class NoSignedPreKeyError(SignalError):
    """The referenced signed prekey does not exist."""

    def __init__(self, signed_prekey_id: int) -> None:
        super().__init__(f"No signed prekey with ID {signed_prekey_id}")
        self.signed_prekey_id = signed_prekey_id


class NoOneTimeKeyError(SignalError):
    """The referenced one-time prekey does not exist."""

    def __init__(self, prekey_id: int) -> None:
        super().__init__(f"No one-time prekey with ID {prekey_id}")
        self.prekey_id = prekey_id


class UntrustedIdentityError(SignalError):
    """The remote identity key changed or is not trusted."""


class InvalidKeyTypeError(InvalidKeyError):
    """Public key does not carry the DjbType (0x05) prefix."""
