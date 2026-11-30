"""Data class labels and propagation rules from section 4.13."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntEnum


class DataClass(IntEnum):
    """Ordered data classes from section 3.3."""

    DC1 = 1
    DC2 = 2
    DC3 = 3
    DC4 = 4


DC1 = DataClass.DC1
DC2 = DataClass.DC2
DC3 = DataClass.DC3
DC4 = DataClass.DC4


@dataclass(frozen=True)
class Label:
    """A data class and its access restrictions from section 4.13."""

    data_class: DataClass
    restrictions: frozenset[str]

    def __post_init__(self) -> None:
        """Keep label restrictions immutable from section 4.13."""
        if not isinstance(self.data_class, DataClass):
            raise TypeError("Data class must be a DataClass")
        if not all(isinstance(item, str) and item for item in self.restrictions):
            raise ValueError("Label restrictions must be non-empty strings")
        object.__setattr__(self, "restrictions", frozenset(self.restrictions))


def combine(labels: Iterable[Label]) -> Label:
    """Propagate the highest class and every restriction from section 4.13."""
    items = tuple(labels)
    if not items:
        raise ValueError("At least one label is required")
    return Label(
        data_class=max(label.data_class for label in items),
        restrictions=frozenset().union(*(label.restrictions for label in items)),
    )
