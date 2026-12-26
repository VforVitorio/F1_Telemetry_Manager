"""Run with python webapp/scripts/check_web_startup.py and a local nginx:alpine image."""

import io
import subprocess
import tarfile
from pathlib import Path
from uuid import uuid4

WEBAPP = Path(__file__).resolve().parents[1]
START_NGINX = r"""
/docker-entrypoint.sh nginx -g 'daemon off;' &
pid=$!
for attempt in $(seq 1 50); do
    if wget -qO /dev/null http://127.0.0.1/ 2>/dev/null; then
        kill "$pid"
        wait "$pid"
        grep -Fq "proxy_set_header X-API-Key \"${F1_API_KEY:-}\";" /etc/nginx/conf.d/default.conf
        exit
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid"
        exit 1
    fi
    sleep 0.1
done
kill "$pid"
exit 1
"""


def build_context(validator):
    dockerfile = (WEBAPP / "Dockerfile").read_text(encoding="utf-8")
    # The local base image already has an index page for the HTTP startup probe.
    runtime = "FROM nginx:alpine" + dockerfile.split("FROM nginx:alpine", 1)[1]
    runtime = runtime.replace("COPY --from=build /app/dist /usr/share/nginx/html\n", "")
    files = {
        "Dockerfile": runtime.encode(),
        "nginx.conf": (WEBAPP / "nginx.conf").read_bytes(),
        "validate-api-key.sh": validator,
    }
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return archive.getvalue()


def main():
    attributes = subprocess.check_output(
        [
            "git",
            "-c",
            "core.autocrlf=true",
            "check-attr",
            "-z",
            "text",
            "eol",
            "--",
            "webapp/validate-api-key.sh",
        ],
        cwd=WEBAPP.parent,
    )
    expected = b"webapp/validate-api-key.sh\0text\0set\0webapp/validate-api-key.sh\0eol\0lf\0"
    if attributes != expected:
        raise RuntimeError(f"Expected Git to check out the validator with LF: {attributes!r}")

    subprocess.run(
        ["docker", "image", "inspect", "nginx:alpine", "--format", "{{.Id}}"], check=True
    )
    validator = (WEBAPP / "validate-api-key.sh").read_bytes().replace(b"\r\n", b"\n")
    image = f"telemetry-web-startup:{uuid4().hex}"
    subprocess.run(
        ["docker", "build", "--pull=false", "--network", "none", "-t", image, "-"],
        input=build_context(validator.replace(b"\n", b"\r\n")),
        check=True,
    )
    try:
        run = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--add-host",
            "backend:127.0.0.1",
        ]
        for label, args in (
            ("unset", []),
            ("empty", ["-e", "F1_API_KEY="]),
            ("valid", ["-e", "F1_API_KEY=test-key"]),
        ):
            started = subprocess.run(
                [*run, *args, "--entrypoint", "sh", image, "-ec", START_NGINX],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=15,
            )
            if started.returncode:
                raise RuntimeError(f"Startup failed with key {label}:\n{started.stdout}")
            print(f"{label}: Nginx served HTTP 200 and rendered the expected header", flush=True)

        rejected = subprocess.run(
            [*run, "-e", "F1_API_KEY=invalid key", image],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=10,
        )
        if rejected.returncode != 1 or "F1_API_KEY contains characters" not in rejected.stdout:
            raise RuntimeError(f"Expected startup to reject the invalid key:\n{rejected.stdout}")
        print("invalid: startup rejected the key", flush=True)
    finally:
        subprocess.run(["docker", "image", "rm", image], check=True)


if __name__ == "__main__":
    main()
