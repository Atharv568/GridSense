
import cv2
import time
import threading
from pathlib import Path
from picamera2 import Picamera2

cv2.setNumThreads(1)

ROOT = Path(__file__).resolve().parent


class VisionEngine:

    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

        self.camera = None
        self.running = False
        self.threads = []

        self.raw_frame = None
        self.frame_time = 0
        self.frame = None
        self.viewers = 0

        self.occupied = None
        self.people_count = 0
        self.last_confidence = 0.0
        self.last_detection = None
        self.vacant_since = None
        self.inference_time = 0
        self.error = None

        self.detection_interval = 10
        self.vacancy_threshold = 120
        self.confidence_threshold = 0.4

        self.net = cv2.dnn.readNetFromCaffe(
            str(ROOT / "models/deploy.prototxt"),
            str(ROOT / "models/mobilenet.caffemodel")
        )

    def start(self):
        if self.running:
            return

        self.stop_event.clear()
        self.running = True

        self.threads = [
            threading.Thread(
                target=self.capture_worker,
                daemon=True
            ),
            threading.Thread(
                target=self.detection_worker,
                daemon=True
            )
        ]

        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stop_event.set()
        self.running = False

        for thread in self.threads:
            thread.join(timeout=10)

    def fail(self, error):
        with self.lock:
            self.error = str(error)
            self.occupied = None
            self.vacant_since = None
            self.frame = None

        self.running = False
        self.stop_event.set()
        print("Vision error:", error, flush=True)

    def capture_worker(self):
        try:
            self.camera = Picamera2()

            config = self.camera.create_video_configuration(
                main={
                    "size": (320, 240),
                    "format": "RGB888"
                },
                controls={"FrameRate": 5},
                buffer_count=4
            )

            self.camera.configure(config)
            self.camera.start()

            self.stop_event.wait(2)

            while not self.stop_event.is_set():

                frame = self.camera.capture_array()

                with self.lock:
                    self.raw_frame = frame.copy()
                    self.frame_time = time.monotonic()
                    viewers = self.viewers

                if viewers > 0:
                    ok, jpeg = cv2.imencode(
                        ".jpg",
                        frame,
                        [cv2.IMWRITE_JPEG_QUALITY, 65]
                    )

                    if ok:
                        with self.lock:
                            self.frame = jpeg.tobytes()

                else:
                    with self.lock:
                        self.frame = None

                self.stop_event.wait(
                    0.05 if viewers else 1
                )

        except Exception as e:
            self.fail(e)

        finally:
            if self.camera is not None:
                try:
                    self.camera.stop()
                finally:
                    self.camera.close()

    def detection_worker(self):

        try:
            while not self.stop_event.is_set():

                with self.lock:
                    frame = (
                        self.raw_frame.copy()
                        if self.raw_frame is not None
                        and time.monotonic() - self.frame_time < 3
                        else None
                    )

                if frame is None:
                    self.stop_event.wait(0.5)
                    continue

                start = time.monotonic()

                blob = cv2.dnn.blobFromImage(
                    frame,
                    scalefactor=0.007843,
                    size=(300, 300),
                    mean=(127.5, 127.5, 127.5),
                    swapRB=False,
                    crop=False
                )

                self.net.setInput(blob)
                detections = self.net.forward()

                people = 0
                best_conf = 0.0

                for i in range(detections.shape[2]):

                    confidence = float(
                        detections[0, 0, i, 2]
                    )

                    class_id = int(
                        detections[0, 0, i, 1]
                    )

                    if (
                        class_id == 15
                        and confidence >= self.confidence_threshold
                    ):
                        people += 1
                        best_conf = max(
                            best_conf, confidence
                        )

                finished = time.monotonic()

                if self.stop_event.is_set():
                    break

                present = people > 0

                with self.lock:

                    if (
                        self.last_detection is not None
                        and finished - self.last_detection > 25
                    ):
                        self.vacant_since = None

                    self.occupied = present
                    self.people_count = people
                    self.last_confidence = best_conf
                    self.last_detection = finished
                    self.inference_time = finished - start

                    if present:
                        self.vacant_since = None

                    elif self.vacant_since is None:
                        self.vacant_since = finished

                print(
                    f"Occupied: {present} | "
                    f"People: {people} | "
                    f"Confidence: {best_conf:.2f} | "
                    f"Detection: {finished-start:.2f}s",
                    flush=True
                )

                self.stop_event.wait(
                    self.detection_interval
                )

        except Exception as e:
            self.fail(e)

    def status(self):

        with self.lock:

            now = time.monotonic()

            valid = (
                self.running
                and self.last_detection is not None
                and now - self.last_detection <= 25
                and now - self.frame_time < 3
                and self.error is None
            )

            vacant = (
                int(now - self.vacant_since)
                if valid
                and self.vacant_since is not None
                else 0
            )

            return {
                "running": self.running,
                "occupied": self.occupied if valid else None,
                "people_count": self.people_count if valid else None,
                "confidence": round(
                    self.last_confidence, 3
                ) if valid else None,
                "inference_time": round(
                    self.inference_time, 2
                ),
                "vacant_seconds": vacant,
                "vacancy_candidate": (
                    valid and vacant >= self.vacancy_threshold
                ),
                "detection_interval": self.detection_interval,
                "viewers": self.viewers,
                "error": self.error
            }


if __name__ == "__main__":

    vision = VisionEngine()
    vision.start()

    try:
        for _ in range(7):
            time.sleep(5)
            print(vision.status(), flush=True)

    finally:
        vision.stop()
