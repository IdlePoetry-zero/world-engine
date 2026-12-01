import pytest

from world_engine.adapters.credentials.native import DesktopKeyringStore
from world_engine.adapters.models.contracts import ProviderConfig, ProviderKind


class TestKeychain(dict):
    __test__ = False

    def set_password(self, service, account, value):
        self[service, account] = value

    def get_password(self, service, account):
        return self.get((service, account))

    def delete_password(self, service, account):
        del self[service, account]


def test_native_store_exact_account_scope_and_idempotent_delete():
    store = DesktopKeyringStore(TestKeychain())
    store.set("world-engine/account/a", "sample")
    assert store.get("world-engine/account/b") is None
    assert store.get("world-engine/account/a") == "sample"
    store.delete("world-engine/account/a")
    store.delete("world-engine/account/a")
    with pytest.raises(ValueError):
        store.get("other-service")


@pytest.mark.parametrize(("kind", "name", "host"), [
    (ProviderKind.OPENAI_COMPATIBLE, "OPENAI", "api.openai.com"),
    (ProviderKind.ANTHROPIC, "ANTHROPIC", "api.anthropic.com"),
])
def test_environment_credentials_are_bound_to_https_provider(kind, name, host):
    opts = dict(provider_id="sample", kind=kind, secret_ref=f"env:WORLD_ENGINE_{name}_API_KEY")
    ProviderConfig(**opts, base_url=f"https://{host}")
    with pytest.raises(ValueError, match="official HTTPS endpoint"):
        ProviderConfig(**opts, base_url="https://example.org")
