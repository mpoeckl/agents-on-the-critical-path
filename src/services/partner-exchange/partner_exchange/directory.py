"""Partner client-application lookup under sections 9.5 and 10.6."""

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from uuid import UUID

import yaml  # type: ignore[import-untyped]


class PartnerDirectory:
    """Map validated client applications to partner partitions."""

    def __init__(self, client_applications: Mapping[str, str]) -> None:
        self._partitions = MappingProxyType(dict(client_applications))

    def partition_of(self, client_application: str) -> str | None:
        """Return the partition for a client application under section 9.5."""
        try:
            application_id = str(UUID(client_application))
        except (ValueError, AttributeError, TypeError):
            return None
        return self._partitions.get(application_id)


def load_partner_directory(path: Path) -> PartnerDirectory:
    """Load a strict client-application directory from sections 9.5 and 10.6."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise ValueError("Invalid partner directory") from None
    if not isinstance(document, dict) or set(document) != {"partners"}:
        raise ValueError("Invalid partner directory")
    partners = document["partners"]
    if not isinstance(partners, list):
        raise ValueError("Invalid partner directory")

    partitions: set[str] = set()
    applications: dict[str, str] = {}
    for partner in partners:
        if not isinstance(partner, dict) or set(partner) != {
            "partition",
            "clientApplications",
            "groups",
            "senderDomains",
        }:
            raise ValueError("Invalid partner directory")
        partition = partner["partition"]
        if (
            not isinstance(partition, str)
            or not partition
            or len(partition) > 63
            or any(
                character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in partition
            )
            or not partition[0].isalpha()
        ):
            raise ValueError("Invalid partner directory")
        if partition in partitions:
            raise ValueError("Invalid partner directory")
        partitions.add(partition)

        for field in ("clientApplications", "groups", "senderDomains"):
            values = partner[field]
            if (
                not isinstance(values, list)
                or not all(
                    isinstance(value, str) and value.strip() == value and value for value in values
                )
                or len(values) != len(set(values))
            ):
                raise ValueError("Invalid partner directory")
        if not partner["clientApplications"]:
            raise ValueError("Invalid partner directory")

        for client_application in partner["clientApplications"]:
            try:
                application_id = str(UUID(client_application))
            except ValueError:
                raise ValueError("Invalid partner directory") from None
            if application_id in applications:
                raise ValueError("Invalid partner directory")
            applications[application_id] = partition
    return PartnerDirectory(applications)
