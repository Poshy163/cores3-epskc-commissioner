"""Run the built S3 radio updater on a synthetic H2 bundle and a mock UART loader."""
import argparse
from pathlib import Path
import struct
import subprocess
import tempfile


def write_bundle(directory):
    # esp_rcp_firmware.h: header + flash arguments + bootloader, partition table and app.
    offsets = (0, 0x8000, 0x10000)
    sizes = (1028, 3072, 4092)
    arguments = b''.join(struct.pack('<II', tag, offset) for tag, offset in enumerate(offsets, 2))
    images = [bytes((i + tag * 31) % 256 for i in range(size)) for tag, size in enumerate(sizes, 2)]
    payloads = [arguments, *images]
    header_size = (len(payloads) + 1) * 12
    header = bytearray(struct.pack('<III', 0xff, header_size, 0))
    offset = header_size
    for tag, data in enumerate(payloads, 1):
        header.extend(struct.pack('<III', tag, len(data), offset))
        offset += len(data)
    image = directory / 'radio_0' / 'rcp_image'
    image.parent.mkdir()
    image.write_bytes(header + b''.join(payloads))
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', required=True, type=Path, help='configured S3 build directory')
    parser.add_argument('--components', required=True, type=Path, help='resolved S3 managed components')
    parser.add_argument('--cc', default='cc')
    args = parser.parse_args()
    tests = Path(__file__).resolve().parent / 'tests'
    flasher = args.components.resolve() / 'espressif__esp-serial-flasher'
    updater = args.components.resolve() / 'espressif__esp_rcp_update'
    source = args.build.resolve() / 'cores3-rcp-updater' / 'esp_rcp_update.c'
    with tempfile.TemporaryDirectory(prefix='rcp-flasher-') as tmp:
        work = Path(tmp)
        for name in ('esp_check.h', 'esp_err.h', 'esp_log.h', 'nvs.h', 'nvs_flash.h',
                     'driver/uart.h', 'driver/gpio.h', 'freertos/FreeRTOS.h', 'freertos/queue.h'):
            path = work / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('#include "rcp_flasher_sdk.h"\n', encoding='ascii')
        image = write_bundle(work)
        subprocess.run([args.cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(work),
                        '-I', str(tests), '-I', str(updater / 'include'), '-I', str(flasher / 'port'),
                        '-I', str(flasher / 'include'), str(source), str(tests / 'rcp_flasher_harness.c'),
                        '-o', str(work / 'test')], check=True)
        subprocess.run([str(work / 'test')], cwd=work, check=True)
        # A bad final segment must be rejected before the valid bootloader is erased.
        bundle = image.read_bytes()
        _, _, args_offset = struct.unpack_from('<III', bundle, 12)
        app_arg = args_offset + 2 * 8
        for position, value in (
            (app_arg + 4, 0x10004),     # target is not sector aligned
            (app_arg + 4, 0x8000),      # overlaps the partition table
            (app_arg + 4, 0xfffff000),  # padding would wrap the 32-bit exclusive end
            (app_arg, 2),               # duplicate bootloader flash command
            (4 * 12 + 8, args_offset),  # source points inside earlier packed data
            (4 * 12 + 4, 0xffffffff),   # source length exceeds the file
        ):
            corrupt = bytearray(bundle)
            struct.pack_into('<I', corrupt, position, value)
            image.write_bytes(corrupt)
            subprocess.run([str(work / 'test'), 'bad-bundle'], cwd=work, check=True)
        image.write_bytes(bundle[:-1])
        subprocess.run([str(work / 'test'), 'bad-bundle'], cwd=work, check=True)
        print('PASS RCP malformed source and target ranges rejected before any erase')


if __name__ == '__main__':
    main()
