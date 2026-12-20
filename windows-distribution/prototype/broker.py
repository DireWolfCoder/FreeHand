"""Synthetic per-user broker adapter contracts; no MSAL, WAM, network, or token persistence is implemented."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .policy import PolicyError, _string


@dataclass(frozen=True)
class Grant:
    subject: str
    audience: str
    purpose: str
    revision: int
    value: str = field(repr=False)
    expires_at: float = field(repr=False)


class RevokedGrant(PolicyError):
    """A token or session belongs to a revoked user, audience, purpose, or grant revision."""


class SyntheticBroker:
    """Thread-safe in-memory adapter modeling WAM/MSAL acquisition and server revocation callbacks.

    Identity providers supply tokens through ``acquire``; this class never calls one itself. Revocation increments a
    generation before deleting tokens, so an in-flight acquisition carrying an old generation cannot repopulate the
    broker. Sessions bind the generation and are denied after revocation even if a caller retained an old token.
    """

    def __init__(self, acquire: Callable[[str, str, str, int], Mapping[str, Any]],
                 clock: Callable[[], float] = time.time):
        self._acquire = acquire
        self._clock = clock
        self._condition = threading.Condition()
        self._generations: dict[tuple[str, str, str], int] = {}
        self._grants: dict[tuple[str, str, str], Grant] = {}
        self._sessions: dict[str, tuple[str, str, str, int]] = {}
        self._revocations: list[tuple[str, str | None, str | None, int]] = []
        self._revocation_sequence = 0
        self._acquiring: set[tuple[str, str, str]] = set()

    @staticmethod
    def _key(subject: str, audience: str, purpose: str) -> tuple[str, str, str]:
        for label, value in (("subject", subject), ("audience", audience), ("purpose", purpose)):
            _string(value, label)
        return subject, audience, purpose

    def _generation(self, key: tuple[str, str, str]) -> int:
        generation = self._generations.get(key, 0)
        # A server callback can arrive before this process has ever seen the user/audience/purpose. Tombstones keep
        # that revocation effective instead of allowing a later first acquisition to start at generation zero.
        for subject, audience, purpose, sequence in self._revocations:
            if (key[0] == subject and (audience is None or key[1] == audience)
                    and (purpose is None or key[2] == purpose)):
                generation = max(generation, sequence)
        return generation

    def token(self, subject: str, audience: str, purpose: str) -> str:
        key = self._key(subject, audience, purpose)
        with self._condition:
            while True:
                generation = self._generation(key)
                grant = self._grants.get(key)
                if grant and grant.revision == generation and grant.expires_at > self._clock():
                    return grant.value
                if grant:
                    self._grants.pop(key, None)
                if key not in self._acquiring:
                    self._acquiring.add(key)
                    self._generations.setdefault(key, generation)
                    break
                # Another caller is acquiring this exact grant. Wait without calling the identity provider twice.
                self._condition.wait(timeout=1)
        try:
            # Do not hold the broker lock while calling an identity provider. Generation is checked again on return.
            response = self._acquire(subject, audience, purpose, generation)
            if not isinstance(response, Mapping):
                raise PolicyError("identity provider returned a non-object response")
            value = response.get("value")
            expires_at = response.get("expires_at")
            _string(value, "identity provider token")
            if (not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool)
                    or expires_at <= self._clock()):
                raise PolicyError("identity provider token expiry must be in the future")
            with self._condition:
                if generation != self._generation(key):
                    raise RevokedGrant("grant was revoked while identity acquisition was in flight")
                self._grants[key] = Grant(subject, audience, purpose, generation, value, float(expires_at))
                return value
        finally:
            with self._condition:
                self._acquiring.discard(key)
                self._condition.notify_all()

    def open_session(self, session_id: str, subject: str, audience: str, purpose: str) -> int:
        key = self._key(subject, audience, purpose)
        _string(session_id, "session_id")
        with self._condition:
            generation = self._generation(key)
            previous = self._sessions.get(session_id)
            if previous and previous != (subject, audience, purpose, generation):
                raise PolicyError("session ID is already bound to another user, audience, purpose, or generation")
            grant = self._grants.get(key)
            if not grant or grant.revision != generation or grant.expires_at <= self._clock():
                raise RevokedGrant("a current unexpired grant is required to open a session")
            self._sessions[session_id] = (subject, audience, purpose, generation)
            return generation

    def authorize(self, session_id: str, subject: str, audience: str, purpose: str) -> None:
        key = self._key(subject, audience, purpose)
        _string(session_id, "session_id")
        with self._condition:
            bound = self._sessions.get(session_id)
            if not bound or bound != (subject, audience, purpose, self._generation(key)):
                raise RevokedGrant("session is unknown, cross-user, or revoked")
            grant = self._grants.get(key)
            if not grant or grant.revision != self._generation(key) or grant.expires_at <= self._clock():
                raise RevokedGrant("session grant is expired or revoked")

    def revoke(self, subject: str, audience: str | None = None, purpose: str | None = None) -> int:
        """Revoke matching grant generations and return the number of unique subject/audience/purpose keys."""
        _string(subject, "subject")
        if audience is not None:
            _string(audience, "audience")
        if purpose is not None:
            _string(purpose, "purpose")
        with self._condition:
            candidates = set(self._generations) | set(self._grants)
            candidates.update(bound[:3] for bound in self._sessions.values())
            keys = {key for key in candidates if key[0] == subject and (audience is None or key[1] == audience)
                    and (purpose is None or key[2] == purpose)}
            self._revocation_sequence += 1
            sequence = self._revocation_sequence
            self._revocations.append((subject, audience, purpose, sequence))
            for key in keys:
                self._generations[key] = max(self._generation(key), sequence)
                self._grants.pop(key, None)
            self._sessions = {sid: bound for sid, bound in self._sessions.items() if bound[:3] not in keys}
            self._condition.notify_all()
            return len(keys)

    def close_session(self, session_id: str) -> bool:
        with self._condition:
            return self._sessions.pop(session_id, None) is not None
