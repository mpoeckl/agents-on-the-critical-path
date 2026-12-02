"""Run the boundary-gateway HTTP health service."""

from critical_path.service import serve

from boundary_gateway.app import app

if __name__ == "__main__":
    serve(app)
