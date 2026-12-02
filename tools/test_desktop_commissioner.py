"""Run the desktop commissioner against a synthetic DTLS peer on IPv4 loopback."""
import argparse
import asyncio
from pathlib import Path
import subprocess


async def run_case(client_path, peer_path, mode):
    peer = await asyncio.create_subprocess_exec(
        peer_path, mode, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client = None
    try:
        port = (await asyncio.wait_for(peer.stdout.readline(), 5)).strip()
        if not port.isdigit():
            raise AssertionError(f"peer failed to bind: {(await peer.stderr.read()).decode()}")
        client = await asyncio.create_subprocess_exec(
            client_path, "127.0.0.1", port.decode(), "123456789",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        petition = await asyncio.wait_for(peer.stdout.readline(), 5)
        assert petition.strip() == b"POST /c/cp", (mode, petition)
        start = asyncio.get_running_loop().time()
        try:
            stdout, _ = await asyncio.wait_for(client.communicate(), 10)
        except asyncio.TimeoutError as exc:
            raise AssertionError(f"{mode}: commissioner failed to exit within 10 seconds") from exc
        elapsed = asyncio.get_running_loop().time() - start
        observed, errors = await asyncio.wait_for(peer.communicate(), 10)
        output = stdout.decode(errors="replace")
        if peer.returncode:
            raise AssertionError(f"{mode}: {errors.decode()}\n{output}")

        expects_dataset = mode in {"success", "close-dataset", "silent-dataset"}
        requests = ["POST /c/ag"] if expects_dataset else []
        assert observed.decode().splitlines() == requests, (mode, observed)
        assert ("POST /c/ag" in output) == expects_dataset, (mode, output)
        assert client.returncode == (0 if mode == "success" else 1), (mode, output)
        assert "ciphersuite=TLS-ECJPAKE-WITH-AES-128-CCM-8" in output, (mode, output)
        if mode == "success":
            assert "ACTIVE OPERATIONAL DATASET" in output and '"loopback"' in output, output
        else:
            assert "ACTIVE OPERATIONAL DATASET" not in output, output
            if mode.startswith("silent-"):
                operation = mode.removeprefix("silent-")
                assert 4 <= elapsed <= 7.5, f"expected a five-second reply timeout, got {elapsed:.2f}s"
                assert f"{operation} reply timed out" in output, output
            elif mode.startswith("close-"):
                operation = mode.removeprefix("close-")
                assert f"{operation}: peer closed before replying" in output, output
            elif mode == "reject-petition":
                assert "petition was declined" in output, output
        print(f"PASS desktop commissioner: {mode} (exit {client.returncode}, {elapsed:.2f}s)", flush=True)
    finally:
        for proc in (client, peer):
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("peer", type=Path)
    args = parser.parse_args()
    for mode in ("success", "close-petition", "silent-petition", "reject-petition",
                 "close-dataset", "silent-dataset"):
        await run_case(args.client.resolve(), args.peer.resolve(), mode)


if __name__ == "__main__":
    asyncio.run(main())
