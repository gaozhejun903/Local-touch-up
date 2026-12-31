"""Deterministic protocol fixture, independent of the application codec."""

import json
import struct
import sys
import time
from pathlib import Path

mode = sys.argv[1]
while header := sys.stdin.buffer.read(8):
    a, b = struct.unpack("<II", header)
    req = json.loads(sys.stdin.buffer.read(a))
    sys.stdin.buffer.read(b)
    method = req["method"]
    data = b""
    result = {}
    error = None
    if method == "hello":
        result = dict(
            protocol=1,
            host_version="test",
            backend=dict(
                available=mode != "unavailable",
                error="No device" if mode == "unavailable" else "",
            ),
        )
    if method == "open":
        assert Path(req["params"]["path"]).exists()
        result = dict(session="abc")
    if method == "render":
        if mode == "crash":
            flag = Path(sys.argv[2])
            if not flag.exists():
                flag.touch()
                sys.exit(1)
        if mode == "delay":
            time.sleep(1)
        if mode in ("bad_request", "decode_failed"):
            error = dict(code=mode, message="example")
        result = dict(image=dict(width=3, height=2, row_bytes=16, format="rgba8"))
        data = (bytes([30, 80, 200, 255]) * 3 + b"pad!") * 2
    response = json.dumps(
        dict(id=req["id"], ok=error is None, error=error, result=result)
    ).encode()
    sys.stdout.buffer.write(
        struct.pack("<II", len(response), len(data)) + response + data
    )
    sys.stdout.buffer.flush()
    if method == "shutdown":
        break
