---
layout: post
title:  "chameleon ultra CLI and firmware with docker"
lang: en
tags: [en, rfid, chameleonultra, firmware, docker]
category: tutorial
published: true
---


my runbook for creating a docker container with dev env for compiling chameleon ultra firmware and cli. docker context must be default (root) to access the device:

```bash
mkdir -p ~/chameleon/data
cd ~/chameleon

cat > Dockerfile <<'EOF'
FROM ubuntu:22.04

ENV TZ=Asia/Shanghai
ENV NRFUTIL_HOME=/opt/nrfutil
ENV GNU_VERSION=12.2.rel1
ENV GNU_INSTALL_ROOT=/usr/local/arm-gnu-toolchain-${GNU_VERSION}-x86_64-arm-none-eabi/bin/
ENV PATH=/root/ChameleonUltra/software/script/venv/bin:${PATH}

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends build-essential ca-certificates curl git libssl-dev nano openocd pkg-config python3 python3-pip python3-venv usbutils xz-utils zip && rm -rf /var/lib/apt/lists/*
RUN pip3 install --no-cache-dir cmake

RUN curl -fsSLo /tmp/nrf-clt.deb https://nsscprodmedia.blob.core.windows.net/prod/software-and-other-downloads/desktop-software/nrf-command-line-tools/sw/versions-10-x-x/10-22-1/nrf-command-line-tools_10.22.1_amd64.deb && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y /tmp/nrf-clt.deb && rm -rf /tmp/nrf-clt.deb /var/lib/apt/lists/*

RUN curl -fsSLo /usr/local/bin/nrfutil https://files.nordicsemi.com/artifactory/swtools/external/nrfutil/executables/x86_64-unknown-linux-gnu/nrfutil && chmod +x /usr/local/bin/nrfutil && nrfutil install device nrf5sdk-tools

RUN curl -fsSL https://armkeil.blob.core.windows.net/developer/Files/downloads/gnu/${GNU_VERSION}/binrel/arm-gnu-toolchain-${GNU_VERSION}-x86_64-arm-none-eabi.tar.xz | tar -xJ -C /usr/local

WORKDIR /root
EOF

cat > docker-compose.yml <<'EOF'
name: chameleon

services:
  chameleon:
    build: .
    image: chameleon-toolchain:latest
    container_name: chameleon
    command: sleep infinity
    privileged: true
    volumes:
      - ./data:/root
      - /dev:/dev
      - /run/udev:/run/udev:ro
    restart: unless-stopped
EOF

docker compose up -d --build --force-recreate
```

download the source code, compile the CLI and set up the python env:

```bash
docker exec -it chameleon bash -ec '
git clone https://github.com/RfidResearchGroup/ChameleonUltra.git
cd ChameleonUltra
cmake -S software/src -B software/src/out -DCMAKE_BUILD_TYPE=Release
cmake --build software/src/out --parallel
python3 -m venv software/script/venv
software/script/venv/bin/pip install -U pip
software/script/venv/bin/pip install -r software/script/requirements.txt
'
```


compile the firmware:

```bash
docker exec -it -w /root/ChameleonUltra -e CURRENT_DEVICE_TYPE=ultra chameleon ./firmware/build.sh
```

flash the device:

```bash
docker exec -it -w /root/ChameleonUltra chameleon ./firmware/flash-dfu-app.sh
```


run the CLI:

```bash
docker exec -it -w /root/ChameleonUltra/software/script chameleon python3 chameleon_cli_main.py
```

```bash
docker compose down
```

