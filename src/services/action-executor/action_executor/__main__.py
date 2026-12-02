"""Run the action-executor HTTP health service and worker."""

from critical_path.service import serve

from action_executor.app import app

if __name__ == "__main__":
    serve(app)
