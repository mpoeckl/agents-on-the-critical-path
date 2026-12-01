"""Start the tool gateway under section 15.5."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "tool_gateway.app:create",
        factory=True,
        host="0.0.0.0",  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
        access_log=False,
    )
