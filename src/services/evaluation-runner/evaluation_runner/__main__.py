"""Command line for the batch evaluation workload, section 15.5."""

import argparse


def main() -> None:
    """Expose the batch workload command line, section 15.5."""
    parser = argparse.ArgumentParser(description="Run evaluation workloads.")
    parser.parse_args()


if __name__ == "__main__":
    main()
