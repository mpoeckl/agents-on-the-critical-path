"""Start the tool gateway under section 15.5."""

from critical_path.service import serve

if __name__ == "__main__":
    serve("tool_gateway.app:create", factory=True)
