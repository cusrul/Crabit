#!/bin/sh
# Fixed actions only. App source is always mounted read-only at /src/app.
set -eu
if [ "$#" -gt 1 ]; then
    exit 2
fi
case "${1-build-a7}" in
    build-a7) exec python3 /opt/crabit/sdk/container/build_a7.py ;;
    build-bw16) exec python3 /opt/crabit/sdk/container/build_bw16.py ;;
    build-bw16-stm32-face)
        exec python3 /opt/crabit/sdk/container/build_bw16.py \
            --product --arduboy30 all ;;
    build-a7-stm32-face)
        exec python3 /opt/crabit/sdk/container/build_a7.py --product ;;
    preview | preview-stm32-face)
        work=$(mktemp -d /work/preview.XXXXXXXX)
        export TMPDIR="$work"
        app=/src/app
        if [ "$1" = preview-stm32-face ]; then
            app=/opt/crabit/sdk/workshop/stm32-face
        fi
        # Stdout is reserved for packed NanoUI frames.
        timeout 120s sh -eu -c '
            cmake -S /opt/crabit/sdk/preview -B "$1" -G Ninja \
                -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
                -DCRABIT_SDK_APP_DIR="$2"
            cmake --build "$1" --target crabit_sdk_preview
        ' sh "$work" "$app" >&2
        exec "$work/crabit_sdk_preview" --stream ;;
    *) exit 2 ;;
esac
