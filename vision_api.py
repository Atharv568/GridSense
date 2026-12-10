
import json
import time
import threading
from http.cookies import SimpleCookie
from urllib.parse import urlsplit


class VisionAPI:

    def __init__(self, vision, auth):
        self.vision = vision
        self.auth = auth
        self.stream_slots = threading.BoundedSemaphore(2)

    def token(self, handler):
        try:
            cookies = SimpleCookie()
            cookies.load(handler.headers.get("Cookie", ""))
            item = cookies.get("gridsense_vision")
            return item.value if item else None
        except Exception:
            return None

    def authorized(self, handler):
        return self.auth.authorized(self.token(handler))

    def reply(self, handler, obj, status=200, cookie=None):
        data = json.dumps(obj).encode()

        handler.send_response(status)
        handler.send_header(
            "Content-Type", "application/json"
        )
        handler.send_header(
            "Content-Length", str(len(data))
        )
        handler.send_header("Cache-Control", "no-store")
        handler.send_header(
            "X-Content-Type-Options", "nosniff"
        )

        if cookie:
            handler.send_header("Set-Cookie", cookie)

        handler.end_headers()
        handler.wfile.write(data)

    def get(self, handler):
        path = urlsplit(handler.path).path

        if path == "/api/vision/status":
            data = self.vision.status()
            data["authenticated"] = self.authorized(handler)
            handler.send_json(data)
            return True

        if path == "/api/vision/stream":

            if not self.authorized(handler):
                handler.send_json(
                    {"error": "Authentication required"}, 401
                )
                return True

            self.stream(handler)
            return True

        return False

    def post(self, handler):

        path = urlsplit(handler.path).path

        if path not in (
            "/api/vision/login",
            "/api/vision/logout"
        ):
            return False

        origin = handler.headers.get("Origin")
        expected = "http://" + handler.headers.get("Host", "")

        if origin != expected:
            handler.send_json(
                {"error": "Invalid origin"}, 403
            )
            return True

        if path == "/api/vision/logout":

            self.auth.logout(self.token(handler))

            self.reply(
                handler,
                {"ok": True},
                cookie=(
                    "gridsense_vision=; Max-Age=0; "
                    "Path=/api/vision; HttpOnly; SameSite=Strict"
                )
            )
            return True

        try:
            length = int(
                handler.headers.get("Content-Length", "0")
            )

            if (
                not 0 < length <= 2048
                or handler.headers.get_content_type()
                != "application/json"
            ):
                raise ValueError()

            body = json.loads(handler.rfile.read(length))

            if not isinstance(body, dict):
                raise ValueError()

        except (ValueError, TypeError):
            handler.send_json(
                {"error": "Invalid login request"}, 400
            )
            return True

        status, token = self.auth.login(body.get("password"))

        if status == 200:

            self.auth.logout(self.token(handler))

            self.reply(
                handler,
                {"ok": True},
                cookie=(
                    f"gridsense_vision={token}; "
                    "Max-Age=1800; Path=/api/vision; "
                    "HttpOnly; SameSite=Strict"
                )
            )

        else:
            handler.send_json(
                {"error": "Login failed"}, status
            )

        return True

    def stream(self, handler):

        if not self.vision.running:
            handler.send_json(
                {"error": "Camera unavailable"}, 503
            )
            return

        if not self.stream_slots.acquire(blocking=False):
            handler.send_json(
                {"error": "Camera viewer limit reached"}, 503
            )
            return

        with self.vision.lock:
            self.vision.viewers += 1

        token = self.token(handler)
        previous = None

        try:
            handler.connection.settimeout(5)

            handler.send_response(200)
            handler.send_header(
                "Content-Type",
                "multipart/x-mixed-replace; boundary=frame"
            )
            handler.send_header("Cache-Control", "no-store")
            handler.send_header(
                "Cross-Origin-Resource-Policy", "same-origin"
            )
            handler.end_headers()

            while (
                self.vision.running
                and self.auth.authorized(token)
            ):

                with self.vision.lock:
                    frame = self.vision.frame
                    fresh = (
                        time.monotonic()
                        - self.vision.frame_time < 3
                    )

                if not fresh:
                    break

                if frame and frame is not previous:

                    header = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n"
                          .encode()
                        + b"\r\n"
                    )

                    handler.wfile.write(
                        header + frame + b"\r\n"
                    )

                    handler.wfile.flush()
                    previous = frame

                time.sleep(0.15)

        except (OSError, ConnectionError):
            pass

        finally:
            with self.vision.lock:
                self.vision.viewers = max(
                    0, self.vision.viewers - 1
                )

            self.stream_slots.release()
            handler.close_connection = True
