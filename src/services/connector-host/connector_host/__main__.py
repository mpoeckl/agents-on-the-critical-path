"""Start the connector host under section 15.5."""

from critical_path.service import serve

if __name__ == "__main__":
    serve("connector_host.app:create", factory=True)
