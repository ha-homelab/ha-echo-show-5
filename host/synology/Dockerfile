FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
RUN apt-get update \
    && apt-get install --no-install-recommends -y adb fastboot usbutils ca-certificates python3 python3-serial unzip file ncurses-bin \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /work
CMD ["bash"]
