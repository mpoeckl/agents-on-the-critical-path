"""Start the Decision API service under section 15.5."""

from critical_path.service import serve

if __name__ == "__main__":
    serve("decision_service.app:create", factory=True)
