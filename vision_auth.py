
import json
import hmac
import secrets
import threading
import time
from pathlib import Path
from power_control import digest


class VisionAuth:

    def __init__(self, config):
        self.config = Path(config)
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = []
        self.session_duration = 1800

    def login(self, password):

        if not isinstance(password, str):
            return 400, None

        if not 1 <= len(password) <= 128:
            return 400, None

        with self.lock:
            now = time.monotonic()

            self.failures = [
                t for t in self.failures
                if now - t < 60
            ]

            self.sessions = {
                token: expiry
                for token, expiry in self.sessions.items()
                if expiry > now
            }

            if len(self.failures) >= 5:
                return 429, None

            try:
                record = json.loads(
                    self.config.read_text()
                )

                valid = hmac.compare_digest(
                    digest(
                        password,
                        bytes.fromhex(record["salt"])
                    ),
                    bytes.fromhex(record["hash"])
                )

            except (OSError, ValueError, KeyError, TypeError):
                return 503, None

            if not valid:
                self.failures.append(now)
                return 403, None

            self.failures.clear()

            if len(self.sessions) >= 16:
                return 429, None

            token = secrets.token_urlsafe(32)

            self.sessions[token] = (
                now + self.session_duration
            )

            return 200, token

    def authorized(self, token):

        if not isinstance(token, str):
            return False

        with self.lock:
            expiry = self.sessions.get(token, 0)

            return expiry > time.monotonic()

    def logout(self, token):

        with self.lock:
            self.sessions.pop(token, None)
