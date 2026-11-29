"""Choose the forge that recognises a remote, with a reported plain-Git fallback."""
from forgetful_factory.forge.model import RepositoryRef
from forgetful_factory.forge.ports import Forge
from forgetful_factory.shared.errors import FactoryError


class ForgeRouter:
    """Every configured forge plus the plain-Git fallback, in recognition order."""

    def __init__(self, forges: tuple[Forge, ...], fallback: Forge):
        self.forges = forges
        self.fallback = fallback
        self.by_name = {forge.forge: forge for forge in forges}
        self.by_name[self.fallback.forge] = self.fallback

    def repository(self, remote: str) -> RepositoryRef:
        for forge in self.forges:
            try:
                return forge.repository(remote)
            except FactoryError:
                continue
        return self.fallback.repository(remote)

    def is_change_request(self, repository: RepositoryRef, url: str) -> bool:
        forge = self.by_name.get(repository.forge)
        if forge is None:
            return False
        return forge.is_change_request(repository, url)

    def explain(self, remote: str) -> str:
        for forge in self.forges:
            try:
                forge.repository(remote)
                return ''
            except FactoryError:
                continue
        return self.fallback.explain(remote)
