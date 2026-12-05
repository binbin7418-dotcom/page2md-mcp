FROM python:3.12-slim

WORKDIR /app
COPY . /app

# Pure standard library - nothing to install.
CMD ["python", "mcp_server.py"]
