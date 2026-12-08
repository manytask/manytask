"""Results of course repository operations across hosting providers."""

from dataclasses import dataclass
from enum import StrEnum

type SpaceId = int | str


class NamespaceAccess(StrEnum):
    APPLIED = "applied"
    EXTERNAL = "externally_managed"


class RepositoryAccess(StrEnum):
    GRANTED = "granted"
    INVITED = "invited"


@dataclass(frozen=True)
class NamespaceBinding:
    space_id: SpaceId
    creator_access: NamespaceAccess
