FROM python:3.12-slim

LABEL org.opencontainers.image.title="mcp-octopus" \
      org.opencontainers.image.description="Zero-dependency Model Context Protocol (MCP) server for Octopus Energy REST and GraphQL APIs" \
      org.opencontainers.image.source="https://github.com/cjelliman/mcp-octopus" \
      org.opencontainers.image.version="1.0.0"

# Ensure unbuffered stdio for MCP JSON-RPC framing and no .pyc files
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create a non-root user (python:3.12-slim already includes ca-certificates)
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin mcpuser

COPY pyproject.toml run_server.py ./
COPY octopus_energy_mcp ./octopus_energy_mcp

RUN chown -R mcpuser:mcpuser /app

USER mcpuser

EXPOSE 8000

ENTRYPOINT ["python", "-u", "-m", "octopus_energy_mcp"]
