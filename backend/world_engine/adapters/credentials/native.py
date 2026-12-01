"""Use only the selected OS-native credential provider."""
import sys

from .windows import CredentialStoreError, CredentialStoreUnavailable, WindowsCredentialStore


class DesktopKeyringStore:
    def __init__(self, backend, backend_name="system_keyring"):
        self.backend = backend
        self.backend_name = backend_name

    @property
    def available(self):
        return self.backend is not None

    def _call(self, method, target, *args):
        WindowsCredentialStore._validate_target(target)
        if self.backend is None:
            raise CredentialStoreUnavailable()
        try:
            return getattr(self.backend, method)("world-engine", target, *args)
        except Exception:
            raise CredentialStoreError(method, 0) from None

    def get(self, target):
        return self._call("get_password", target)

    def set(self, target, value):
        payload = WindowsCredentialStore._encode_secret(value)
        payload[:] = bytes(len(payload))
        self._call("set_password", target, value)

    def delete(self, target):
        if self.get(target) is not None:
            self._call("delete_password", target)


def system_credential_store():
    if sys.platform == "win32":
        return WindowsCredentialStore()
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring
        else:
            return DesktopKeyringStore(None)
        backend = Keyring()
        if backend.priority > 0:
            return DesktopKeyringStore(backend, "macos_keychain" if sys.platform == "darwin" else "secret_service")
    except (ImportError, RuntimeError):
        pass
    return DesktopKeyringStore(None)
