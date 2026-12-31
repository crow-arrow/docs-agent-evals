"""The sign-in to the hub: one password, and a signed cookie."""

import hashlib
import hmac
import time
from collections import defaultdict, deque

COOKIE = "docs_agent_hub"
SESSION_SECONDS = 12 * 60 * 60
MAX_WRONG = 5
WRONG_SECONDS = 15 * 60


class Session:
    """A signed cookie. A new password makes every older cookie invalid."""

    def __init__(self, password: str, key: bytes):
        self.password = password
        self.key = hmac.new(key, password.encode(), hashlib.sha256).digest()
        self.wrong: dict[str, deque] = defaultdict(deque)

    def _sign(self, expires: str) -> str:
        return hmac.new(self.key, expires.encode(), hashlib.sha256).hexdigest()

    def new_cookie(self) -> str:
        expires = str(int(time.time()) + SESSION_SECONDS)
        return f"{expires}.{self._sign(expires)}"

    def is_valid(self, cookie: str) -> bool:
        expires, _, signature = cookie.partition(".")
        if not hmac.compare_digest(signature.encode(), self._sign(expires).encode()):
            return False
        return int(expires) > time.time()

    def is_blocked(self, ip: str) -> bool:
        times = self.wrong[ip]
        while times and times[0] < time.monotonic() - WRONG_SECONDS:
            times.popleft()
        if not times:
            del self.wrong[ip]
        return len(times) >= MAX_WRONG

    def is_right(self, ip: str, password: str) -> bool:
        if hmac.compare_digest(password.encode(), self.password.encode()):
            self.wrong.pop(ip, None)
            return True
        self.wrong[ip].append(time.monotonic())
        return False
