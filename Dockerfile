FROM python:3.12-slim
LABEL io.modelcontextprotocol.server.name="io.github.binbin7418-dotcom/page2md-mcp"

WORKDIR /app
COPY . /app

# Pure standard library - nothing to install.
CMD ["python", "mcp_server.py"]
