"""Test Docker file selection and the static preview without binding a public port."""
import argparse
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
from http.client import HTTPConnection, HTTPException


def docker(*args, data=None):
    return subprocess.run(["docker", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def check_context():
    # Use a synthetic checkout so a broken ignore rule cannot send local data to Docker.
    allowed = {"README.md", "paperarena/core.py", "paperarena/examples/demo/ALFA.csv",
               "paperarena/examples/q1-2017/AAPL.csv", "paperarena/examples/q1-2017/SOURCE.md"}
    probes = {"paperarena/probe.py", "paperarena/probe.txt", "paperarena/assets/probe.js",
              "paperarena/fixtures/probe.csv", "paperarena/examples/demo/probe.csv",
              "paperarena/examples/q1-2017/probe.csv", ".env"}
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        shutil.copyfile(Path(__file__).resolve().parents[1] / ".dockerignore", base / ".dockerignore")
        for name in allowed | probes:
            path = base / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        raw = docker("buildx", "build", "-f", "-", "--output=type=tar,dest=-", tmp,
                     data=b"FROM scratch\nCOPY . /\n")
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            names = {Path(entry.name).as_posix() for entry in archive if entry.isfile()}
        if names != allowed:
            raise RuntimeError(f"Unexpected Docker inputs. Extra {names - allowed}, missing {allowed - names}")
    print("Docker excluded every dummy file and included all expected inputs.", flush=True)


def get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def check_preview(image):
    cid = docker("run", "-d", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "-p", "127.0.0.1::8080", image).decode().strip()
    try:
        address = docker("port", cid, "8080/tcp").decode().strip()
        host, port = address.rsplit(":", 1)
        if host != "127.0.0.1":
            raise RuntimeError("Preview must be on loopback")
        deadline = time.monotonic() + 20
        while True:
            try:
                status, page = get(int(port), "/")
                break
            except (OSError, HTTPException):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
        if status != 200 or b"PaperArena" not in page or b"Historical prices from Cam Nugent" not in page:
            raise RuntimeError(f"Preview returned an unexpected page (HTTP {status})")
        if docker("exec", cid, "id", "-u").strip() == b"0":
            raise RuntimeError("Preview is running as root")
        if docker("exec", cid, "ls", "-A", "/site").strip() != b"index.html":
            raise RuntimeError("Preview directory should contain only the demo")
        if docker("exec", cid, "cat", "/site/index.html") != page:
            raise RuntimeError("Served HTML differs from the built demo")
        for path in ("/panel/inputs.json", "/summary.csv", "/shared-portfolio.json", "/.env"):
            if get(int(port), path)[0] != 404:
                raise RuntimeError(f"Unexpected response for {path}")
        print("Verified the read-only, non-root dashboard and excluded paths.", flush=True)
    finally:
        docker("rm", "-f", cid)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="local Docker image tag")
    args = parser.parse_args()
    check_context()
    check_preview(args.image)
