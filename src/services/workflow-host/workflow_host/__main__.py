"""Run the workflow-host health service and worker."""

import os

import uvicorn

from workflow_host.app import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
        access_log=False,
    )
