"""Authentication manager: login, token caching, and authenticated request retry.

All authenticated API calls go through :meth:`AuthManager.oem` / :meth:`AuthManager.tob`.
Those attach the current token and, on a rejection, recover once and retry. How they recover
depends on why the token was refused: an expired one is replaced immediately, a session taken
over by another client is reclaimed under a cool-down, and refused credentials stop the call.

Single session per account
--------------------------
The cloud keeps **one** live session per account: a new login immediately invalidates the
previous token, which then fails every request. Home Assistant therefore shares one session
slot with the vendor's mobile app — whoever logged in last owns it.

Two consequences shape this class:

* **Never log in when a stored token would do.** The session is loaded from the token store
  first, so a restart does not evict the app.
* **Never log in in a tight loop.** When the session is taken away, an immediate re-login
  steals it straight back, the app re-logs in, and the two sides ping-pong forever — hammering
  the account and breaking both clients. Re-login is therefore rate limited with a growing
  cool-down, so a user actively using the app is left alone and Home Assistant recovers on
  its own once the app goes idle.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ..const import ENCRYPT_KEY, EP_LOGIN, EP_TOKEN_EXTEND
from ..exceptions import (
    AuthError,
    CredentialsRejectedError,
    SessionTakeoverError,
    TokenExpiredError,
)
from ..redact import redact_path
from ..transport.http import HttpTransport
from .signer import encrypt_password
from .store import Session, TokenStore

_LOGGER = logging.getLogger(__name__)

# Cool-down before reclaiming a session that was taken over, indexed by how many takeovers
# happened recently. The first one retries immediately, because a single unexplained
# rejection is usually a one-off. Further ones back off: a takeover shortly after we
# reclaimed the session means another client is actively using the account, and racing it
# helps nobody. An expired token does not come through here at all under normal conditions —
# see `_async_relogin` — except past `EXPIRY_RELOGIN_LIMIT`, where it falls back to this path.
LOGIN_BACKOFF_SECONDS: tuple[float, ...] = (0.0, 60.0, 300.0, 900.0)

# A takeover this long after the previous one is unrelated, so the counter starts over. Also
# the window `EXPIRY_RELOGIN_LIMIT` counts expiries in, so a burst of either is judged on the
# same timescale.
EVICTION_FORGET_SECONDS = 1800.0

# An expired token is replaced without the takeover back-off, because expiry is not a fight
# over the session. But the reading of the cloud's business code is reconstructed rather than
# documented: if it is wrong, this branch would re-login forever against a client that keeps
# reclaiming the session. Past this many expiries inside EVICTION_FORGET_SECONDS the branch
# stops trusting its own reading and falls back to the cool-down.
EXPIRY_RELOGIN_LIMIT = 5


def _jwt_expiry(token: str | None) -> float | None:
    """Read the `exp` claim (epoch seconds) from a JWT access token, or None.

    The access token is a JWT carried behind a short region prefix (`eu_A_<header>.<payload>.
    <sig>`); the prefix has no dots, so splitting on "." isolates the payload regardless. The
    signature is not verified — this only reads the self-declared expiry to decide when to
    prolong the session, and a token the cloud would reject is still caught by the request
    retry path. Any malformed token yields None (unknown expiry), never an exception.
    """
    if not token:
        return None
    parts = token.split(".")
    if len(parts) < 2:
        return None
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, binascii.Error):
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    return float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None


class AuthManager:
    """Owns the account session and produces authenticated requests."""

    def __init__(
        self,
        transport: HttpTransport,
        store: TokenStore,
        *,
        account: str = "",
        password: str = "",
        country: str = "RU",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._transport = transport
        self._store = store
        self._account = account
        self._password = password
        self._country = country
        self._token: str | None = None
        self._clock = clock or time.monotonic
        self._last_login: float | None = None
        self._last_eviction: float | None = None
        self._evictions = 0
        self._expiry_window_start: float | None = None
        self._expiries_in_window = 0

    @property
    def evictions(self) -> int:
        """How many times in a row the session was taken over by another client."""
        return self._evictions

    def _cooldown(self) -> float:
        index = min(self._evictions, len(LOGIN_BACKOFF_SECONDS) - 1)
        return LOGIN_BACKOFF_SECONDS[index]

    def _expiry_within_budget(self) -> bool:
        """Whether another expiry may still take the fast path (no back-off) this window.

        Shares `EVICTION_FORGET_SECONDS` with the takeover counter deliberately: both are
        asking the same question — is this a burst worth distrusting? — just for different
        readings of the cloud's response.
        """
        now = self._clock()
        if (
            self._expiry_window_start is None
            or now - self._expiry_window_start > EVICTION_FORGET_SECONDS
        ):
            self._expiry_window_start = now
            self._expiries_in_window = 0
        self._expiries_in_window += 1
        return self._expiries_in_window <= EXPIRY_RELOGIN_LIMIT

    def _note_eviction(self) -> float:
        """Record a takeover and return how long to wait before reclaiming the session."""
        now = self._clock()
        if (
            self._last_eviction is not None
            and now - self._last_eviction > EVICTION_FORGET_SECONDS
        ):
            self._evictions = 0
        self._last_eviction = now
        cooldown = self._cooldown()
        self._evictions += 1
        return cooldown

    async def async_get_token(self) -> str:
        """Return a usable access token, logging in only if none is cached/stored."""
        if self._token:
            return self._token
        session = await self._store.load()
        if session and session.access_token:
            self._token = session.access_token
            return self._token
        return await self.async_login()

    async def async_saved_session(self) -> Session | None:
        """Observe the account without ever triggering an automatic login."""
        return await self._store.load()

    @property
    def country(self) -> str:
        return self._country

    async def async_login(self) -> str:
        """Perform a fresh login and persist the session.

        Unconditional: the cool-down belongs to :meth:`_async_recover`, which is the only
        path that can loop. An explicit login (setup, re-authentication) must always run.
        """
        if not (self._account and self._password):
            raise AuthError("no credentials available to authenticate")

        body = {
            "loginAccount": self._account,
            "password": encrypt_password(ENCRYPT_KEY, self._password),
            "pushToken": "",
            "countryCode": self._country,
            "isRedirectLogin": False,
        }
        data = await self._transport.oem_request(EP_LOGIN, body)
        info = data.get("data") if isinstance(data.get("data"), dict) else {}
        token = (info or {}).get("accessToken")
        if not token:
            raise AuthError("login succeeded but returned no access token")
        self._token = str(token)
        self._last_login = self._clock()
        await self._store.save(
            Session(
                access_token=self._token,
                account=self._account,
                region=self._transport.region,
                uid=str((info or {}).get("uid", "")),
            )
        )
        return self._token

    async def async_refresh_token(self) -> str:
        """Mint a new session because the user asked for one.

        The takeover cool-down is reset rather than respected: it exists to stop the
        integration racing the mobile app on its own initiative, and this is not the
        integration's initiative. Leaving the counter raised would also make the next few
        polls pay for a debt the user has just settled by hand.

        The expiry budget is reset for the same reason: it exists to stop distrusting the
        expiry classification during a burst this login had nothing to do with.
        """
        self._evictions = 0
        self._last_eviction = None
        self._expiry_window_start = None
        self._expiries_in_window = 0
        return await self._async_relogin()

    def token_seconds_remaining(self, now: float | None = None) -> float | None:
        """Seconds until the current token's self-declared expiry, or None if unreadable.

        Wall-clock, not the monotonic `_clock` used for cool-downs: the JWT `exp` is an epoch
        timestamp, so it must be compared against epoch time. Returns None when there is no
        token or its expiry cannot be parsed — the caller then simply does not pre-empt.
        """
        expiry = _jwt_expiry(self._token)
        if expiry is None:
            return None
        return expiry - (now if now is not None else time.time())

    async def async_extend_token(self) -> str:
        """Prolong the current session in place instead of logging in again.

        A fresh login mints a new session and so evicts the mobile app; `token/extend` renews
        the *same* session, which is why it is the gentle way to stay authenticated and the
        one safe to run pre-emptively. It needs a live token to sign with, so it cannot rescue
        an already-expired one — that is `_async_relogin`'s job, and this falls back to it if
        the cloud returns nothing usable. The takeover and expiry counters are left untouched:
        prolonging a healthy session is neither a fight nor an expiry.
        """
        data = await self.oem(EP_TOKEN_EXTEND, {})
        info = data.get("data") if isinstance(data.get("data"), dict) else {}
        token = (info or {}).get("accessToken")
        if not token:
            return await self._async_relogin()
        self._token = str(token)
        session = await self._store.load()
        await self._store.save(
            Session(
                access_token=self._token,
                account=self._account,
                region=self._transport.region,
                uid=session.uid if session else "",
            )
        )
        return self._token

    async def _async_relogin(self) -> str:
        """Drop the current session and mint a new one.

        The stored session is cleared *before* the login rather than overwritten after it:
        a login that fails must not leave a token behind that :meth:`async_get_token`
        would later hand out as usable.
        """
        self._token = None
        await self._store.clear()
        return await self.async_login()

    async def _async_recover(self) -> str:
        """Handle a token rejected for a reason we cannot name: assume it was taken over.

        Reclaiming is delayed while another client keeps taking the session back, otherwise
        the two sides ping-pong: every reclaim logs the other one out, which makes it log in
        again, which logs us out. Waiting lets the other client finish; Home Assistant picks
        the session up on a later cycle.
        """
        cooldown = self._note_eviction()
        self._token = None
        await self._store.clear()
        if cooldown and self._last_login is not None:
            waited = self._clock() - self._last_login
            if waited < cooldown:
                raise SessionTakeoverError(
                    "the account session is in use by another client; "
                    f"retrying in {int(cooldown - waited)}s"
                )
        return await self.async_login()

    async def _async_authenticated(
        self,
        request: Callable[..., Awaitable[dict[str, Any]]],
        path: str,
        payload: Any,
    ) -> dict[str, Any]:
        """Attach the current token to `request` and retry once if it turns out unusable.

        Which retry applies depends on why the token was refused: an expired one is
        replaced via :meth:`_async_relogin` and the call retried right away, unless
        `EXPIRY_RELOGIN_LIMIT` expiries have already happened inside the same window, in
        which case it is treated as a takeover instead — the classification is reconstructed
        from fixtures, not documented, so an unbounded fast path would be a way to re-login
        forever if that reading is wrong; a session taken over by another client goes
        through :meth:`_async_recover`'s cool-down before retrying; refused credentials stop
        the call rather than resending them. The retried call sits outside the `except` that
        triggered it, so a second failure propagates instead of looping.
        """
        safe = redact_path(path)
        token = await self.async_get_token()
        try:
            result = await request(path, payload, access_token=token)
        except CredentialsRejectedError:
            # The credentials themselves were refused. Logging in would resend them.
            _LOGGER.debug("%s: the cloud refused the credentials, not retrying", safe)
            raise
        except TokenExpiredError:
            if self._expiry_within_budget():
                _LOGGER.debug(
                    "%s: token expired, signing in again (%s of %s allowed in this window)",
                    safe,
                    self._expiries_in_window,
                    EXPIRY_RELOGIN_LIMIT,
                )
                token = await self._async_relogin()
            else:
                # Past the budget the expiry reading is no longer trusted; say so, because
                # this is the line that tells us the code mapping is wrong in the field.
                _LOGGER.debug(
                    "%s: %s expiries inside the window, treating this one as a takeover",
                    safe,
                    self._expiries_in_window,
                )
                token = await self._async_recover()
            result = await request(path, payload, access_token=token)
        except AuthError:
            _LOGGER.debug("%s: token refused for an unnamed reason, reclaiming", safe)
            token = await self._async_recover()
            result = await request(path, payload, access_token=token)
        return result

    async def oem(self, path: str, payload: Any = None) -> dict[str, Any]:
        """Authenticated OEM request. See :meth:`_async_authenticated` for the retry contract."""
        return await self._async_authenticated(self._transport.oem_request, path, payload)

    async def tob(self, path: str, payload: Any = None) -> dict[str, Any]:
        """Authenticated ToB request. See :meth:`_async_authenticated` for the retry contract."""
        return await self._async_authenticated(self._transport.tob_request, path, payload)
