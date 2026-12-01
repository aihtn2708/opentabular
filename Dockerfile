# OpenTabular server image.
#
#   docker build -t opentabular .
#   docker run -p 7979:7979 -v otab-project:/project -e OTAB_PASSWORD=change-me opentabular
#
# The project (model, data, dashboards) lives in the /project volume, so it
# survives restarts and upgrades. An empty volume starts an empty project;
# OTAB_EXAMPLE=sales fills it with the example on first start.
# See SELF-HOSTING.md.

# Any image with Python 3.10+ works: point this at your own registry's mirror if needed.
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

# Optional features: excel, postgres, snowflake, bigquery, mcp, dialects.
ARG EXTRAS=excel,postgres,mcp

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/otab/bin:$PATH \
    OTAB_PROJECT=/project \
    OTAB_HOST=0.0.0.0 \
    PORT=7979 \
    OTAB_ACCESS_LOG=1

# git records browser changes (optional); tini forwards stop signals.
RUN if ! command -v git >/dev/null || ! command -v tini >/dev/null; then \
      apt-get update && apt-get install -y --no-install-recommends git tini ca-certificates \
      && rm -rf /var/lib/apt/lists/*; \
    fi \
    && python3 -m venv /opt/otab

COPY pyproject.toml README.md LICENSE /tmp/otab-src/
COPY src /tmp/otab-src/src
# Wheels in deploy/wheels (from deploy/download-wheels.sh) allow a build with no access to PyPI.
COPY deploy/wheels /tmp/otab-wheels
RUN if ls /tmp/otab-wheels/*.whl >/dev/null 2>&1; then \
      /opt/otab/bin/pip install --no-cache-dir --no-index --find-links /tmp/otab-wheels "/tmp/otab-src[${EXTRAS}]"; \
    else \
      /opt/otab/bin/pip install --no-cache-dir "/tmp/otab-src[${EXTRAS}]"; \
    fi \
    && rm -rf /tmp/otab-src /tmp/otab-wheels

COPY examples /opt/otab/examples
COPY deploy/docker-entrypoint.sh /usr/local/bin/otab-entrypoint

RUN useradd --system --uid 10001 --user-group --home-dir /project --shell /usr/sbin/nologin otab \
    && mkdir -p /project && chown otab:otab /project && chmod 0755 /usr/local/bin/otab-entrypoint

USER otab
WORKDIR /project
VOLUME /project
EXPOSE 7979

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python3 -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '7979'), timeout=4)"

ENTRYPOINT ["tini", "--", "otab-entrypoint"]
CMD ["serve"]
