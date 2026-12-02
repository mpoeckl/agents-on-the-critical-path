"""Run the notification-service HTTP health service."""

import os

import uvicorn

from notification_service.app import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104
        port=int(os.environ.get("PORT", "8000")),
        access_log=False,
    )
