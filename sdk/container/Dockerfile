# syntax=docker/dockerfile:1.7
# Local single-App preview, STM32 A7 builder and BW16 pair builder. Never
# flashes, powers or deploys.
#
# Build from the repository root:
#   docker build -t crabit-sdk-a7:local -f sdk/container/Dockerfile .
#
# The App is not part of the image. At runtime it is mounted read-only at
# /src/app, the build workspace is a tmpfs at /work, and only /export is a
# writable host mount. See sdk/container/README.md for the exact smoke command.
ARG UBUNTU_VERSION=22.04
ARG ARM_TOOLCHAIN_FILE=gcc-arm-none-eabi-10.3-2021.10-x86_64-linux.tar.bz2
ARG ARM_TOOLCHAIN_SHA256=97dbb4f019ad1650b732faffcc881689cedc14e2b7ee863d390e0a41ef16c9a3
ARG ARM_TOOLCHAIN_URL=https://developer.arm.com/-/media/Files/downloads/gnu-rm/10.3-2021.10/gcc-arm-none-eabi-10.3-2021.10-x86_64-linux.tar.bz2

# The official ARM GNU Arm Embedded release that matches the repository's
# existing 10.3-2021.10 Windows toolchain. The checksum is verified by BuildKit.
FROM ubuntu:${UBUNTU_VERSION} AS toolchain
ARG ARM_TOOLCHAIN_FILE
ARG ARM_TOOLCHAIN_SHA256
ARG ARM_TOOLCHAIN_URL
RUN apt-get update \
 && apt-get install --yes --no-install-recommends bzip2 \
 && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:${ARM_TOOLCHAIN_SHA256} \
    ${ARM_TOOLCHAIN_URL} \
    /tmp/${ARM_TOOLCHAIN_FILE}
RUN mkdir -p /opt/arm-none-eabi \
 && tar -xjf "/tmp/${ARM_TOOLCHAIN_FILE}" \
      -C /opt/arm-none-eabi --strip-components=1 \
 && rm "/tmp/${ARM_TOOLCHAIN_FILE}" \
 && /opt/arm-none-eabi/bin/arm-none-eabi-gcc --version

# Realtek AmebaD platform, its Linux toolchain and Arduino CLI for the BW16
# pair. The platform index pins both tools; the image build downloads exactly
# those and keeps them outside the App mount.
FROM ubuntu:${UBUNTU_VERSION} AS bw16
ENV DEBIAN_FRONTEND=noninteractive
ARG ARDUINO_CLI_VERSION=1.6.0
ARG ARDUINO_CLI_SHA256=321ee249f44c78053234fec0f36101092bc6021bf24939e15e0cc2449c5ed250
ARG REALTEK_INDEX=https://github.com/ambiot/ambd_arduino/raw/master/Arduino_package/package_realtek_amebad_index.json
RUN apt-get update  && apt-get install --yes --no-install-recommends ca-certificates tar  && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:${ARDUINO_CLI_SHA256}     https://github.com/arduino/arduino-cli/releases/download/v${ARDUINO_CLI_VERSION}/arduino-cli_${ARDUINO_CLI_VERSION}_Linux_64bit.tar.gz     /tmp/arduino-cli.tar.gz
RUN tar -xzf /tmp/arduino-cli.tar.gz -C /usr/local/bin arduino-cli  && rm /tmp/arduino-cli.tar.gz  && arduino-cli version
ENV ARDUINO_DIRECTORIES_DATA=/opt/arduino
RUN arduino-cli core update-index --additional-urls "${REALTEK_INDEX}"  && arduino-cli core install realtek:AmebaD@3.1.9 --additional-urls "${REALTEK_INDEX}"  && arduino-cli core list  && rm -rf /opt/arduino/staging /opt/arduino/tmp  && test -x /opt/arduino/packages/realtek/tools/ameba_d_asdk_toolchain/1.0.1/bin/arm-none-eabi-gcc  && test -x /opt/arduino/packages/realtek/tools/ameba_d_tools/1.1.3/postbuild_img2_arduino_linux  && test -f /opt/arduino/packages/realtek/hardware/AmebaD/3.1.9/variants/common_libs/lib_arduino.a

FROM ubuntu:${UBUNTU_VERSION}

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PATH=/opt/arm-none-eabi/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ARDUINO_DIRECTORIES_DATA=/opt/arduino \
    ARDUINO_DIRECTORIES_USER=/work/arduino-user \
    ARDUINO_DIRECTORIES_DOWNLOADS=/work/arduino-downloads

RUN apt-get update \
 && apt-get install --yes --no-install-recommends \
      ca-certificates \
      cmake \
      g++ \
      ninja-build \
      python3 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=toolchain /opt/arm-none-eabi /opt/arm-none-eabi
COPY --from=bw16 /opt/arduino /opt/arduino
COPY --from=bw16 /usr/local/bin/arduino-cli /usr/local/bin/arduino-cli

# Fail the image build if the fixed tools are not runnable.
RUN arm-none-eabi-gcc --version \
 && arm-none-eabi-g++ --version \
 && cmake --version \
 && ninja --version \
 && python3 --version \
 && arduino-cli version

# Keep the SDK/firmware closure fixed in the image. The App itself is mounted
# at runtime, so application sources never become part of this image.
WORKDIR /opt/crabit
COPY README.md /opt/crabit/README.md
COPY firmware/shared /opt/crabit/firmware/shared
COPY firmware/stm32 /opt/crabit/firmware/stm32
COPY firmware/rtl8720dn/NanoUI /opt/crabit/firmware/rtl8720dn/NanoUI
COPY libraries/NanoUI /opt/crabit/libraries/NanoUI
COPY libraries/BW16_BLE_Spam /opt/crabit/libraries/BW16_BLE_Spam
COPY sdk/cmake /opt/crabit/sdk/cmake
COPY sdk/container/build_a7.py sdk/container/build_bw16.py sdk/container/entrypoint.sh /opt/crabit/sdk/container/
COPY docs/nanoui/arduboy30-catalog.json /opt/crabit/docs/nanoui/arduboy30-catalog.json
COPY sdk/include /opt/crabit/sdk/include
COPY sdk/internal /opt/crabit/sdk/internal
COPY sdk/preview /opt/crabit/sdk/preview
COPY sdk/workshop/stm32-face /opt/crabit/sdk/workshop/stm32-face
COPY tools/crabit_sdk.py /opt/crabit/tools/crabit_sdk.py
COPY tools/crabit_sdk_manifest.py /opt/crabit/tools/crabit_sdk_manifest.py
COPY tools/crabit_sdk_resources.py /opt/crabit/tools/crabit_sdk_resources.py
COPY tools/build_bw16_split_games.py /opt/crabit/tools/build_bw16_split_games.py
COPY tools/build_diagnostics.py /opt/crabit/tools/build_diagnostics.py
COPY tools/check_bw16_image.py /opt/crabit/tools/check_bw16_image.py
COPY tools/bw16_shared_headers.json /opt/crabit/tools/bw16_shared_headers.json
COPY tools/bw16_split_app_registry.json /opt/crabit/tools/bw16_split_app_registry.json
COPY tools/flash_bw16.py /opt/crabit/tools/flash_bw16.py
COPY tools/crabit_cdc.py /opt/crabit/tools/crabit_cdc.py
COPY tools/inspect_stm32_a7_offline.py /opt/crabit/tools/inspect_stm32_a7_offline.py
COPY tools/check_stm32_recovery_app.py /opt/crabit/tools/check_stm32_recovery_app.py
COPY tools/crabit_boot_record.py /opt/crabit/tools/crabit_boot_record.py

RUN chmod 0555 /opt/crabit/sdk/container/entrypoint.sh

RUN groupadd --gid 1000 crabit \
 && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/crabit \
      --shell /usr/sbin/nologin crabit \
 && mkdir -p /work \
 && chmod 1777 /work

USER crabit
WORKDIR /work

ENTRYPOINT ["/opt/crabit/sdk/container/entrypoint.sh"]
