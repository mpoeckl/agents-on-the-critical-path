# Update the Python digest after reviewing: docker buildx imagetools inspect python:3.12-slim-bookworm
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.10
COPY pyproject.toml uv.lock ./
COPY src ./src
# SERVICE is declared after the steps that all services share, so that the builds of the
# services reuse those layers.
ARG SERVICE
RUN uv sync --locked --no-dev --no-editable --package "$SERVICE"

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin service
COPY config/telemetry/allowlist.yaml /app/config/telemetry/allowlist.yaml
COPY contracts /app/contracts
COPY db /app/db
ARG SERVICE
ENV SERVICE=${SERVICE} PATH="/app/.venv/bin:${PATH}"
COPY --from=build /app/.venv /app/.venv
USER 10001
CMD ["sh", "-c", "exec python -m \"$(printf '%s' \"$SERVICE\" | tr '-' '_')\""]
