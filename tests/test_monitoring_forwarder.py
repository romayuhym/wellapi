import json
import urllib.request

import pytest

from wellapi.build.monitoring import FORWARDER_CODE


def _sns_event(state: str) -> dict:
    message = {
        "AlarmName": "ShiProdApi5xx",
        "NewStateValue": state,
        "NewStateReason": "Threshold Crossed: 3 datapoints",
        "StateChangeTime": "2026-07-22T09:00:00.000+0000",
        "AlarmArn": (
            "arn:aws:cloudwatch:us-east-2:125905311728:alarm:ShiProdApi5xx"
        ),
    }
    return {"Records": [{"Sns": {"Message": json.dumps(message)}}]}


@pytest.fixture
def sent_requests(monkeypatch):
    calls: list[urllib.request.Request] = []

    def fake_urlopen(req, timeout=None):
        calls.append(req)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.test/hook")
    return calls


def _run(event) -> None:
    namespace: dict = {}
    exec(FORWARDER_CODE, namespace)  # noqa: S102
    namespace["handler"](event, None)


def test_alarm_state_posts_red_embed(sent_requests):
    _run(_sns_event("ALARM"))

    assert len(sent_requests) == 1
    req = sent_requests[0]
    assert req.full_url == "https://discord.test/hook"
    body = json.loads(req.data.decode())
    embed = body["embeds"][0]
    assert embed["title"] == "\U0001f534 ALARM: ShiProdApi5xx"
    assert embed["color"] == 0xE74C3C
    assert embed["description"] == "Threshold Crossed: 3 datapoints"
    assert "us-east-2" in embed["url"]
    assert "ShiProdApi5xx" in embed["url"]


def test_ok_state_posts_green_embed(sent_requests):
    _run(_sns_event("OK"))

    body = json.loads(sent_requests[0].data.decode())
    embed = body["embeds"][0]
    assert embed["title"] == "\U0001f7e2 OK: ShiProdApi5xx"
    assert embed["color"] == 0x2ECC71


def test_multiple_records_post_multiple_messages(sent_requests):
    event = {
        "Records": _sns_event("ALARM")["Records"]
        + _sns_event("OK")["Records"]
    }
    _run(event)

    assert len(sent_requests) == 2
