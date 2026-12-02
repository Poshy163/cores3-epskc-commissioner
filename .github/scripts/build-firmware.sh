#!/usr/bin/env bash
# Runs inside the pinned ESP-IDF CI container for production and candidate builds.
set -euo pipefail
esptool_path=$(python tools/prepare_esptool.py --target /tmp/commissioner-host-tools)
export PYTHONPATH="$esptool_path${PYTHONPATH:+:$PYTHONPATH}"
rcp_epoch=$(git log -1 --format=%ct -- rcp)
rcp_epoch=${rcp_epoch:-$(git log -1 --format=%ct)}
SOURCE_DATE_EPOCH="$rcp_epoch" IDF_TARGET=esp32h2 idf.py -C rcp -B "$PWD/build-rcp" \
    -D SDKCONFIG="$PWD/build-rcp/sdkconfig" -D RCP_SOURCE_DATE_EPOCH="$rcp_epoch" build
idf.py -B build -DRCP_BUILD_DIR="$PWD/build-rcp" build
python tools/test_rcp_flasher.py --build build --components managed_components
python tools/check_openthread_build.py build-rcp build
mkdir -p firmware
cp build/bootloader/bootloader.bin firmware/bootloader.bin
cp build/partition_table/partition-table.bin firmware/partition-table.bin
cp build/epskc_commissioner.bin firmware/epskc-commissioner-app.bin
cp build/rcp_fw.bin firmware/rcp-fw.bin
(cd build && python -m esptool --chip esp32s3 merge-bin -o ../firmware/cores3-epskc-commissioner.bin @flash_args)
python tools/release_manifest.py --write "$(git rev-parse HEAD)" --elf build/epskc_commissioner.elf
