
import threading
import time


class OccupancyControl:

    def __init__(self, engine, vision):
        self.engine = engine
        self.vision = vision

        self.enabled = False
        self.delay = 120

        self.selected = {"lights", "fan"}
        self.controlled = set()

        self.lock = threading.RLock()
        self.stop_event = threading.Event()

        self.thread = None
        self.enabled_since = None
        self.last_action = "Observation mode"
        self.last_error = None

        self.saved_watts = 0
        self.vacancy_handled = False
        self.epoch = engine.epoch

    def configure(self, enabled):

        if type(enabled) is not bool:
            raise ValueError("Enabled must be boolean")

        with self.lock:
            self.enabled = enabled

            if not enabled:
                self.controlled.clear()
                self.saved_watts = 0
            else:
                self.controlled.intersection_update(
                    self.selected
                )
                self.saved_watts = sum(
                    self.engine.device(i)["w"]
                    for i in self.controlled
                )
            self.enabled_since = time.monotonic()
            self.vacancy_handled = False
            self.last_error = None
            self.last_action = (
                "Occupancy automation enabled"
                if enabled
                else "Observation mode"
            )

    def manual_override(self, device_id):

        with self.lock:

            self.controlled.discard(device_id)

            self.saved_watts = sum(
                self.engine.device(i)["w"]
                for i in self.controlled
            )

    def start(self):

        if self.thread and self.thread.is_alive():
            return

        self.stop_event.clear()

        self.thread = threading.Thread(
            target=self.worker,
            daemon=True
        )

        self.thread.start()

    def stop(self):
        self.stop_event.set()

        if self.thread:
            self.thread.join(timeout=5)

    def worker(self):

        while not self.stop_event.wait(2):

            try:
                self.evaluate()

            except Exception as e:

                with self.lock:
                    self.last_error = str(e)
                    self.enabled = False
                    self.last_action = (
                        "Automation disabled after error"
                    )

                print(
                    "Occupancy control error:",
                    e,
                    flush=True
                )

    def evaluate(self):

        with self.engine.lock:
            with self.lock:

                if self.engine.epoch != self.epoch:
                    self.epoch = self.engine.epoch
                    self.enabled = False
                    self.controlled.clear()
                    self.saved_watts = 0
                    self.vacancy_handled = False
                    self.last_action = "Workspace reset"
                    return

                for device_id in list(self.controlled):

                    d = self.engine.device(device_id)

                    if d["desired"] or d["on"]:
                        self.controlled.discard(device_id)

                self.saved_watts = sum(
                    self.engine.device(i)["w"]
                    for i in self.controlled
                )

                if not self.enabled:
                    return

                v = self.vision.status()

                if (
                    not v["running"]
                    or v["error"]
                    or v["occupied"] is None
                ):
                    self.enabled_since = time.monotonic()
                    self.last_action = (
                        "Detection unavailable: no switching"
                    )
                    return

                if v["occupied"] is True:

                    self.vacancy_handled = False

                    if not self.controlled:
                        return

                    if (
                        not self.engine.s["running"]
                        or not self.engine.s["auto"]
                        or not self.engine.s["restore"]
                    ):
                        self.last_action = (
                            "Restoration waiting: automatic mode paused"
                        )
                        return

                    restored = []

                    for device_id in sorted(
                        self.controlled,
                        key=lambda i: -self.engine.device(i)["priority"]
                    ):

                        d = self.engine.device(device_id)

                        if (
                            device_id not in self.selected
                            or d["priority"] >= 4
                            or d["desired"]
                            or d["on"]
                            or d["pending"]
                            or d["shed"]
                        ):
                            self.controlled.discard(device_id)
                            continue

                        capacity = (
                            self.engine.s["limit"]
                            - self.engine.s["reserve"]
                        )

                        if (
                            self.engine.total() + d["w"]
                            > capacity
                        ):
                            continue

                        if self.engine.on(d, "occupancy"):
                            d["desired"] = True
                            self.controlled.discard(device_id)
                            restored.append(d["name"])

                    self.saved_watts = sum(
                        self.engine.device(i)["w"]
                        for i in self.controlled
                    )

                    if restored:

                        self.last_action = (
                            "Occupancy restoration: "
                            + ", ".join(restored)
                        )

                        self.engine.log(
                            self.last_action,
                            "good",
                            "Vision"
                        )

                        self.engine.evaluate()
                        self.engine.commit()

                    elif self.controlled:

                        self.last_action = (
                            "Restoration waiting: insufficient capacity"
                        )

                    return

                if (
                    not self.engine.s["running"]
                    or not self.engine.s["auto"]
                ):
                    self.enabled_since = time.monotonic()
                    self.last_action = (
                        "Simulation or automatic mode paused"
                    )
                    return

                vacancy = min(
                    v["vacant_seconds"],
                    int(
                        time.monotonic()
                        - self.enabled_since
                    )
                )

                if vacancy < self.delay:
                    self.last_action = (
                        f"Verifying vacancy: "
                        f"{vacancy}/{self.delay}s"
                    )
                    return

                if self.vacancy_handled:
                    return

                self.vacancy_handled = True

                switched = []

                for device_id in sorted(self.selected):

                    d = self.engine.device(device_id)

                    if (
                        not d["on"]
                        or d["priority"] >= 4
                        or d["pending"]
                        or d["shed"]
                    ):
                        continue

                    d["desired"] = False

                    self.engine.off(d, "occupancy")

                    self.controlled.add(device_id)

                    switched.append(d["name"])

                if switched:

                    self.saved_watts = sum(
                        self.engine.device(i)["w"]
                        for i in self.controlled
                    )

                    self.last_action = (
                        "Vacancy shutdown: "
                        + ", ".join(switched)
                    )

                    self.engine.log(
                        self.last_action,
                        "good",
                        "Vision"
                    )

                    self.engine.evaluate()
                    self.engine.commit()

                else:
                    self.last_action = (
                        "Vacant: no eligible loads"
                    )

    def status(self):

        with self.lock:

            return {
                "enabled": self.enabled,
                "vacancy_delay": self.delay,
                "selected": sorted(self.selected),
                "controlled": sorted(self.controlled),
                "avoided_watts": self.saved_watts,
                "last_action": self.last_action,
                "error": self.last_error,
                "automatic_restoration": True,
                "mode": "simulation"
            }
