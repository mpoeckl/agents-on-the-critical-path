# Update the Python digest after reviewing: /azure image-digests docker.io/library/python:3.12-slim-trixie
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.10
COPY pyproject.toml uv.lock ./
COPY src ./src
# SERVICE is declared after the steps that all services share, so that the builds of the
# services reuse those layers.
ARG SERVICE
RUN uv sync --locked --no-dev --no-editable --package "$SERVICE"

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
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
