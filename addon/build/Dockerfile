# Base add-on image. Build it with addon/build/build.sh. SV-051 adds the Supervisor manifest.
# CPython 3.12.12 on Debian 13, pinned by the multi-platform index digest.
FROM python:3.12.12-slim-trixie@sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c AS build
WORKDIR /app
COPY docs/quality/uv-bootstrap.txt ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --only-binary=:all: --require-hashes -r uv-bootstrap.txt
ENV UV_NO_CONFIG=1 UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-build --no-install-project
COPY src src
# Offline, so the build backend can only be the one inside the hash-pinned uv.
RUN uv sync --locked --no-dev --no-editable --offline

FROM python:3.12.12-slim-trixie@sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c AS runtime
# opuslib-next loads this library with ctypes. A Debian update that replaces the version fails
# the build here and needs a new notice review.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libopus0=1.5.2-2 \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* /var/log/apt /var/log/dpkg.log
COPY --from=build /app/.venv /app/.venv
# Notices that the wheels omit. docs/quality/dependencies.toml records their digests.
COPY docs/provenance/notices /app/notices
# The onnxruntime wheel sends usage events to Microsoft unless this is set before its import.
ENV PATH=/app/.venv/bin:$PATH ORT_DISABLE_TELEMETRY=1
USER 10001:10001
CMD ["python", "-I", "-m", "mikrobi.runtime"]
