"""The secret goes to the administrator's address and nowhere else."""
from unittest.mock import Mock

import pytest

from quiz.quiz import AdaptiveQuizXBlock

SITE = {"BACKEND_URL": "http://backend:8100", "BACKEND_SECRET": "the-secret"}


def site_settings(block, values, **services):
    services["settings"] = Mock(get_settings_bucket=lambda xblock: values)
    block.runtime.service = lambda _, name: services.get(name)


@pytest.fixture
def requests_sent(monkeypatch, block):
    sent = []
    del block._api  # the real one, not the fake backend

    def send(url, **options):
        sent.append((url, options["headers"]))
        return Mock(status_code=200, text="", json=lambda: {"success": True})
    monkeypatch.setattr("quiz.quiz.requests.get", send)
    monkeypatch.setattr("quiz.quiz.requests.post", send)
    return sent


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_requests_carry_the_secret(block, requests_sent, method):
    site_settings(block, SITE)
    block._api("/x", method=method)
    assert requests_sent == [("http://backend:8100/x", {"X-Backend-Secret": "the-secret"})]


def test_an_author_cannot_send_the_secret_somewhere_else(block, requests_sent):
    block.backend_url = "http://my-own-server"
    site_settings(block, SITE)
    block._api("/x")
    site_settings(block, {"BACKEND_SECRET": "the-secret"})
    block._api("/x")
    assert requests_sent == [("http://backend:8100/x", {"X-Backend-Secret": "the-secret"}), ("http://my-own-server/x", {})]


def test_the_secret_never_reaches_a_page(block):
    site_settings(block, SITE)
    for page in (block.student_view(), block.studio_view()):
        assert "the-secret" not in str(page.to_dict())
    assert "backend:8100" not in str(block.student_view().to_dict())


def test_open_edx_can_find_the_settings():
    """Open edX looks up XBLOCK_SETTINGS by this name. The Tutor plugin writes the same one."""
    assert AdaptiveQuizXBlock.block_settings_key == "adaptivequiz"
