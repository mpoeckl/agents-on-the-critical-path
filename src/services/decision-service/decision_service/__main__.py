"""Start the Decision API service under section 15.5."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "decision_service.app:create",
        factory=True,
        host="0.0.0.0",  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
        access_log=False,
    )
