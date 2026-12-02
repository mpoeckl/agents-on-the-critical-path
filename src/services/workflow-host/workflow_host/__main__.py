"""Run the workflow-host health service and worker."""

import os

import uvicorn

if os.environ.get("ZONE") == "cloud":
    from workflow_host.cloud import app
else:
    from workflow_host.app import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
        access_log=False,
    )
