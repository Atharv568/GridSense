
import cv2
import time
from picamera2 import Picamera2

cv2.setNumThreads(1)

net = cv2.dnn.readNetFromCaffe(
    "models/deploy.prototxt",
    "models/mobilenet.caffemodel"
)

cam = Picamera2()

config = cam.create_still_configuration(
    main={"size": (320, 240), "format": "RGB888"}
)

cam.configure(config)
cam.start()

try:
    time.sleep(2)

    frame = cam.capture_array()

    start = time.monotonic()

    blob = cv2.dnn.blobFromImage(
        frame,
        scalefactor=0.007843,
        size=(300, 300),
        mean=(127.5, 127.5, 127.5),
        swapRB=False,
        crop=False
    )

    net.setInput(blob)
    detections = net.forward()

    elapsed = time.monotonic() - start

    people = 0

    for i in range(detections.shape[2]):
        confidence = float(detections[0, 0, i, 2])
        class_id = int(detections[0, 0, i, 1])

        if class_id == 15 and confidence >= 0.4:
            people += 1
            print(
                f"Human detected: {confidence * 100:.1f}%",
                flush=True
            )

    print("People detected:", people)
    print("Occupied:", people > 0)
    print(f"Processing time: {elapsed:.2f} seconds")

finally:
    cam.stop()
    cam.close()
