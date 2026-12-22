"""Download the exact Apache-2.0 SmolLM2 quantization used in the release."""

import hashlib
import os
import shutil
import sys
import urllib.request
from pathlib import Path

REVISION = "09816acd5d99df7be770d85ea30822623dab342c"
WEIGHTS = "SmolLM2-135M-Instruct-Q4_K_M.gguf"
SHA256 = "2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d"


def fetch(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/resolve/{REVISION}/{WEIGHTS}"
    partial = target.with_suffix(".partial")
    with (
        urllib.request.urlopen(url, timeout=120) as response,
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out)
    with partial.open("rb") as data:
        if hashlib.file_digest(data, "sha256").hexdigest() != SHA256:
            raise ValueError(
                "Downloaded model fingerprint differs from the pinned revision"
            )
    os.replace(partial, target)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
