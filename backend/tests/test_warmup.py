from app.core.config import settings


def test_warmup_is_uncached_and_empty(client):
    response = client.get(f"{settings.API_PREFIX}/warmup")
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
