"""Password-protected, optional local OS power control."""
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time

SOCKET = '/run/gridsense-power.sock'
ROUNDS = 600_000

def digest(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), salt, ROUNDS)

def configure(path):
    path = Path(path)
    password = getpass.getpass('Choose a NEW dashboard power-control password (12+ characters): ')
    if len(password) < 12 or len(password) > 128:
        raise SystemExit('Use 12–128 characters.')
    if password != getpass.getpass('Repeat password: '):
        raise SystemExit('Passwords did not match.')
    salt = secrets.token_bytes(16)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.power-admin-' + secrets.token_hex(8))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'salt': salt.hex(), 'hash': digest(password, salt).hex()}, f)
    os.replace(temp, path)

class PowerControl:
    def __init__(self, config, socket_path=SOCKET, dispatch=None):
        self.config = Path(config)
        self.socket_path = socket_path
        self.dispatch = dispatch or self._dispatch
        self.lock = threading.Lock()
        self.failures = []
        self.pending = False

    def available(self):
        return self.config.is_file() and Path(self.socket_path).is_socket()

    def _dispatch(self, action):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(8)
            client.connect(self.socket_path)
            client.sendall((action + '\n').encode('ascii'))
            with client.makefile('rb') as stream:
                if stream.readline(100) != b'OK\n':
                    raise RuntimeError('Power helper did not accept the request.')

    def request(self, action, password, before):
        if action not in ('shutdown', 'restart') or not isinstance(password, str) or not 1 <= len(password) <= 128:
            return 400, 'Invalid power request.'
        with self.lock:
            if self.pending:
                return 409, 'A power action is already scheduled.'
            if not self.available():
                return 503, 'Power control is not configured on this server.'
            now = time.monotonic()
            self.failures = [t for t in self.failures if now-t < 60]
            if len(self.failures) >= 5:
                return 429, 'Too many attempts. Try again in one minute.'
            try:
                record = json.loads(self.config.read_text())
                valid = hmac.compare_digest(digest(password, bytes.fromhex(record['salt'])), bytes.fromhex(record['hash']))
            except (OSError, ValueError, KeyError, TypeError):
                return 503, 'Power-control credentials are unavailable.'
            if not valid:
                self.failures.append(now)
                return 403, 'Incorrect administrator password.'
            self.failures.clear()
            try:
                before()
                self.dispatch(action)
            except Exception:
                return 503, 'Power request failed. Simulation may be paused; use SSH to check the server.'
            self.pending = True
            return 202, 'Power action scheduled. The server will disconnect shortly.'

if __name__ == '__main__':
    import sys
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python3 power_control.py data/power-admin.json')
    configure(sys.argv[1])
