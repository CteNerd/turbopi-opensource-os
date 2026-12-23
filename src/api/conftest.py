"""API test wiring: protected routes are default-deny, so legacy API tests install an allow-all stub.

The real gate is covered by ``src/security/test_auth_api.py``, which installs a real AuthService."""
import pytest

from security.auth import Principal
from security.service import Decision


class _AllowAll:
    def decide(self, method, path, headers, source):
        return Decision(200, principal=Principal('test-client', 'test', 'admin', 'operator'))


@pytest.fixture(autouse=True)
def _legacy_api_auth_stub(request):
    from main import APIHandler
    previous = APIHandler._auth
    APIHandler._auth = _AllowAll()
    yield
    APIHandler._auth = previous
