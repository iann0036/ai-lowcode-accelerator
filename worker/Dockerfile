FROM alpine:latest

RUN apk --no-cache add \
    ca-certificates \
    python3 \
    py3-pip \
    curl \
    wget \
    git

# Install uv
RUN curl -LsSf https://astral.sh/uv/install.sh | sh
ENV PATH="/root/.local/bin:$PATH"

WORKDIR /root/

COPY . /root/

# Generate uv.lock inside the image, then sync into /root/.venv
RUN /root/.local/bin/uv lock --project /root && \
    /root/.local/bin/uv sync --project /root --frozen

# Install mcpo as a uv "tool" (default main; override via build arg)
# mcpo declares an unbounded "mcp>=1.12.4"; mcp 2.x renamed streamablehttp_client
# to streamable_http_client, so pin below 2.0 until mcpo supports the new API.
ARG MCPO_REF=main
RUN /root/.local/bin/uv tool install "git+https://github.com/KablamoOSS/mcpo.git@${MCPO_REF}" --with "mcp<2"

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD wget --no-verbose --tries=1 --spider http://localhost:8080/health || exit 1

# Run using the uv-managed venv interpreter
CMD ["/root/.venv/bin/python", "/root/main.py"]
