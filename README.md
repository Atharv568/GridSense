# GridSense Pro

A local energy management and occupancy monitoring prototype for Raspberry Pi. Developed as an ECE mini-project, with physical energy metering and appliance actuation planned for the major project.

## Features

- Seven simulated appliances, shared dashboard and SQLite history.
- Linear-regression demand forecasting, priority-based load shedding and restoration.
- Simulated compressor protection and workstation shutdown.
- CSI camera occupancy detection using OpenCV, Picamera2 and MobileNet-SSD.
- Password-protected camera stream and occupancy configuration.
- Local operation over Wi-Fi without internet after installation.

## Setup

On Raspberry Pi OS with a supported CSI camera and Python 3.9 or newer:

```sh
sudo apt update
sudo apt install python3-opencv python3-picamera2
```

Obtain compatible MobileNet-SSD Caffe weights and place them at `models/mobilenet.caffemodel` (see models/README.md). The matching network definition must be at `models/deploy.prototxt`. The supplied model files are omitted from this publication package because their redistribution provenance has not been established.

Configure camera authentication from the project directory:

```sh
python3 -c 'from power_control import configure; configure("data/vision-admin.json")'
```

The shared credential utility labels its prompt as power-control; the path above configures only the camera password. Use 12–128 characters.

```sh
python3 app.py
```

Open `http://<Pi-IP>:8080` on the same trusted network. For automatic startup, run `bash install_service.sh` as the normal Pi user.

## Architecture

Browser dashboard → Python HTTP/JSON server → simulation engine and SQLite.
CSI camera → Picamera2 → OpenCV DNN → occupancy controller → simulated appliance state.

Camera capture is configured for 320×240 at 5 fps; detection runs at 10-second intervals. Live JPEG encoding is performed when viewers are connected.

## Scope and security

Electrical readings and appliance actuation are simulated. No physical mains control or metering is included. The HTTP service is intended only for a trusted local demonstration network, not internet exposure. General simulation controls and occupancy metadata are not authenticated. Camera authentication uses salted PBKDF2 hashes and temporary sessions. Optional OS power control requires a separate privileged socket helper not included in this export.

Runtime data and credentials are excluded. Do not commit them. Use a stable 5.1 V / 2.5 A supply for Raspberry Pi 3B.

## Tests

`python3 -m unittest discover -s tests -v`

The exported tests require the camera dependencies and model files because the server initializes the vision engine. Hardware and integration tests have not been rerun during packaging.

## Roadmap

Physical energy meters, distributed sensor nodes, isolated actuators, verified feedback and electrical safety protections.
