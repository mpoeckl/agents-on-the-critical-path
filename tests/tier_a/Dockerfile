FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.10
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --package critical-path-framework
RUN uv pip install --python /app/.venv/bin/python --no-deps \
    mssql-python==1.19.0 mssql-python-odbc==18.6.2.2 mssql-python-rs==0.5.0

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin service
ENV PATH="/app/.venv/bin:${PATH}" PYTHONPATH="/app"
COPY --from=build /app/.venv /app/.venv
COPY config/models /app/config/models
COPY config/exchange/partners.yaml /app/config/exchange/partners.yaml
COPY tests/tier_a /app/tier_a
COPY samples/hello-world/commit_sample_change.py /app/samples/hello-world/commit_sample_change.py
USER 10001
CMD ["python", "-m", "tier_a"]
