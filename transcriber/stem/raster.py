import base64
import hashlib
from pathlib import Path
import subprocess
import sys

from ..png import DeliveryError, png_dimensions

WORKER_TIMEOUT = 10
WORKER = Path(__file__).resolve().with_name("raster_worker.py")


def normalize_raster(asset):
    try:
        result = subprocess.run([sys.executable, "-I", str(WORKER), asset["media_type"]],
                                input=asset["payload"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=WORKER_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return None, "decode_timeout"
    if result.returncode == 2:
        return None, "unsupported_or_invalid_raster"
    if result.returncode != 0:
        raise DeliveryError("Raster worker failed; install the pinned delivery requirements")
    try:
        width, height = png_dimensions(result.stdout)
    except DeliveryError:
        return None, "invalid_worker_output"
    return {"png_sha256": hashlib.sha256(result.stdout).hexdigest(),
            "width": width, "height": height, "size": len(result.stdout),
            "payload_base64": base64.b64encode(result.stdout).decode("ascii")}, None
