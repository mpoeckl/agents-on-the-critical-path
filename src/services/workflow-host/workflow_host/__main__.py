"""Run the workflow-host health service and worker."""

import os

from critical_path.service import serve

if os.environ.get("ZONE") == "cloud":
    from workflow_host.cloud import app
else:
    from workflow_host.app import app

if __name__ == "__main__":
    serve(app)
