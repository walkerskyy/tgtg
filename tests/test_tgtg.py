"""Tests for scanner-specific tgtg glue (not the upstream package itself)."""

import json
import pathlib
from datetime import datetime, timezone
from os import getenv
from typing import Any
from urllib.parse import urljoin

import pytest
import requests
import responses
import tgtg
from pytest_mock.plugin import MockerFixture
from tgtg.exceptions import TgtgAPIError, TgtgLoginError

from tgtg_scanner.captcha import CaptchaChallenge
from tgtg_scanner.models import Config
from tgtg_scanner.tgtg_client import TgtgClient, extract_datadome, normalize_cookie, resolve_user_agent

BASE_URL = tgtg.BASE_URL


def _datadome_sdk():
    responses.add(
        responses.POST,
        "https://api-sdk.datadome.co/sdk/",
        json={"status": 200, "cookie": "datadome=testdd;"},
        status=200,
    )


def test_cookie_helpers():
    assert normalize_cookie(None) is None
    assert normalize_cookie("abc") == "datadome=abc"
    assert normalize_cookie("datadome=xyz; Path=/") == "datadome=xyz; Path=/"
    assert normalize_cookie("abc==") == "datadome=abc=="


def test_configured_cookie_uses_session_jar():
    client = TgtgClient(cookie=normalize_cookie("old-cookie"), user_agent="TGTG/test")
    request = client.session.prepare_request(requests.Request("POST", urljoin(BASE_URL, tgtg.REFRESH_ENDPOINT)))

    assert request.headers["Cookie"] == "datadome=old-cookie"
    assert client.session.cookies.get("datadome") == "old-cookie"
    assert "Cookie" not in client._headers
    assert "Cookie" not in client.session.headers


@responses.activate
def test_rejected_cookie_is_replaced_on_retry():
    _datadome_sdk()
    sent_cookies = []

    def refresh(request):
        sent_cookies.append(request.headers.get("Cookie"))
        if request.headers.get("Cookie") != "datadome=testdd":
            return 403, {}, '{"error": "stale cookie"}'
        return 200, {"Set-Cookie": "datadome=newdd; Path=/"}, json.dumps({"access_token": "new-at", "refresh_token": "new-rt"})

    responses.add_callback(responses.POST, urljoin(BASE_URL, tgtg.REFRESH_ENDPOINT), callback=refresh)
    client = TgtgClient(
        email="test@example.com",
        access_token="old-at",
        refresh_token="old-rt",
        cookie=normalize_cookie("old-cookie"),
        user_agent="TGTG/test",
    )

    client.login()

    assert sent_cookies == ["datadome=old-cookie", "datadome=testdd"]
    assert client.access_token == "new-at"
    assert extract_datadome(client) == "newdd"


@responses.activate
def test_refresh_rotates_cookie_without_sending_set_cookie_attributes():
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.REFRESH_ENDPOINT),
        json={"access_token": "new-at", "refresh_token": "new-rt"},
        headers={"Set-Cookie": "datadome=new-cookie; Domain=.apptoogoodtogo.com; Path=/; Secure; HttpOnly"},
    )
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT),
        json={"mobile_bucket": {"items": []}},
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="old-at",
        refresh_token="old-rt",
        cookie=normalize_cookie("old-cookie"),
        user_agent="TGTG/test",
    )

    client.login()
    client.get_favorites()

    assert responses.calls[-1].request.headers["Cookie"] == "datadome=new-cookie"
    assert responses.calls[-1].request.headers["authorization"] == "Bearer new-at"
    assert extract_datadome(client) == "new-cookie"


def test_default_user_agent_uses_current_android_device(mocker: MockerFixture):
    mocker.patch("tgtg.get_last_apk_version", return_value="26.11.20")

    client = TgtgClient()

    assert client.user_agent.startswith("TGTG/26.11.20 ")
    assert "Android 17; Pixel 8 Pro" in client.user_agent
    assert client.version == "26.11.20"


def test_custom_user_agent_keeps_sdk_version_in_sync():
    client = TgtgClient(user_agent=resolve_user_agent(apk_version="26.11.20"))

    assert client.version == "26.11.20"


def test_resolve_user_agent():
    assert resolve_user_agent() is None
    assert resolve_user_agent(user_agent="Custom") == "Custom"
    assert resolve_user_agent(apk_version="22.11.11").startswith("TGTG/22.11.11 ")


@responses.activate
def test_login_with_browser_pin_fallback_to_polling(mocker: MockerFixture):
    """Empty browser PIN falls through to upstream email-link polling."""
    mocker.patch("tgtg_scanner.tgtg_client.prompt_via_browser", return_value="")
    mocker.patch("tgtg.time.sleep", return_value=None)
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.AUTH_BY_EMAIL_ENDPOINT),
        json={"state": "WAIT", "polling_id": "poll-1"},
        status=200,
    )
    responses.add(responses.POST, urljoin(BASE_URL, tgtg.AUTH_POLLING_ENDPOINT), status=202)
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.AUTH_POLLING_ENDPOINT),
        json={"access_token": "at", "refresh_token": "rt"},
        status=200,
        headers={"Set-Cookie": "datadome=dd; Path=/"},
    )
    client = TgtgClient(email="test@example.com", user_agent="TGTG/test")
    client.login()
    assert client.access_token == "at"
    assert client.refresh_token == "rt"


@responses.activate
def test_login_with_tokens_and_datadome():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.REFRESH_ENDPOINT),
        json={"access_token": "new_at", "refresh_token": "new_rt"},
        status=200,
        headers={"Set-Cookie": "datadome=newdd; Path=/"},
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="old_at",
        refresh_token="old_rt",
        cookie=normalize_cookie("olddd"),
        user_agent="TGTG/test",
    )
    client.login()
    assert client.access_token == "new_at"
    assert extract_datadome(client)


@responses.activate
def test_get_favorites_loads_all_pages(tgtg_item: dict):
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT),
        json={"mobile_bucket": {"items": [tgtg_item] * 100}},
        status=200,
    )
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT),
        json={"mobile_bucket": {"items": [tgtg_item] * 2}},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    favorites = client.get_favorites()
    assert len(favorites) == 102
    bodies = []
    for call in responses.calls:
        if call.request.url and tgtg.API_BUCKET_ENDPOINT in call.request.url:
            assert isinstance(call.request.body, (str, bytes))
            bodies.append(json.loads(call.request.body))
    assert bodies[0]["paging"] == {"page": 0, "size": 100}
    assert bodies[1]["paging"] == {"page": 1, "size": 100}


@pytest.mark.tgtg_api
def test_tgtg_api(item_properties: dict):
    config = Config("config.ini") if pathlib.Path("config.ini").is_file() else Config()
    env_file = getenv("GITHUB_ENV")
    kwargs: dict[str, Any] = {
        "email": config.tgtg.username,
        "timeout": config.tgtg.timeout,
        "access_token_lifetime": config.tgtg.access_token_lifetime,
        "max_polling_tries": config.tgtg.max_polling_tries,
        "polling_wait_time": config.tgtg.polling_wait_time,
        "access_token": config.tgtg.access_token,
        "refresh_token": config.tgtg.refresh_token,
        "cookie": normalize_cookie(config.tgtg.datadome),
    }
    if ua := resolve_user_agent(config.tgtg.user_agent, config.tgtg.apk_version):
        kwargs["user_agent"] = ua
    client = TgtgClient(**kwargs)

    if env_file:
        creds = client.get_credentials()
        with open(env_file, "a", encoding="utf-8") as file:
            file.write(f"TGTG_ACCESS_TOKEN={creds['access_token']}\n")
            file.write(f"TGTG_REFRESH_TOKEN={creds['refresh_token']}\n")
            file.write(f"TGTG_COOKIE={creds['datadome_cookie']}\n")

    items = client.get_favorites() or client.get_items(favorites_only=True)
    assert items
    item = items[0]
    item_id = item.get("item", {}).get("item_id")
    for prop in item_properties.get("GLOBAL_PROPERTIES", []):
        assert prop in item
    for prop in item_properties.get("ITEM_PROPERTIES", []):
        assert prop in item.get("item", {})
    for prop in item_properties.get("PRICE_PROPERTIES", []):
        assert prop in item.get("item", {}).get("price_including_taxes")
    client.set_favorite(item_id, False)
    client.set_favorite(item_id, True)
    assert client.get_item(item_id).get("item", {}).get("item_id") == item_id


@responses.activate
def test_login_raises_when_refresh_fails_without_email():
    """When no email configured and refresh fails, TgtgAPIError propagates."""
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.REFRESH_ENDPOINT),
        status=403,
        body='{"url":"https://geo.captcha-delivery.com/interstitial/..."}',
    )
    client = TgtgClient(
        access_token="stale_at",
        refresh_token="stale_rt",
        cookie=normalize_cookie("stale_dd"),
        user_agent="TGTG/test",
    )
    with pytest.raises(TgtgAPIError):
        client.login()
    assert client.captcha is not None  # challenge recorded on the refresh-403 path


@responses.activate
def test_login_poll_interstitial_records_challenge_without_stdin(mocker: MockerFixture):
    """A datadome interstitial on the PIN-poll path raises TgtgLoginError and records the challenge."""
    mocker.patch("tgtg_scanner.tgtg_client.prompt_via_browser", return_value="")
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.AUTH_BY_EMAIL_ENDPOINT),
        json={"state": "WAIT", "polling_id": "poll-1"},
        status=200,
    )
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.AUTH_POLLING_ENDPOINT),
        status=403,
        body='{"url":"https://geo.captcha-delivery.com/interstitial/poll"}',
    )
    client = TgtgClient(email="test@example.com", user_agent="TGTG/test")

    with pytest.raises(TgtgLoginError):
        client.login()
    assert client.captcha is not None
    assert "captcha-delivery.com" in client.captcha.url


@responses.activate
def test_get_payment_methods():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "paymentMethod/v2"),
        json={"consumer_saved_psp_payment_methods": [{"identifier": "1111", "display_value": "•••• 4444"}]},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    result = client.get_payment_methods()
    assert result["consumer_saved_psp_payment_methods"][0]["identifier"] == "1111"
    assert responses.calls[0].request.body in (None, "", b"")


@responses.activate
def test_get_payment_methods_for_item():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "paymentMethod/v2/item/123"),
        json={"payment_methods": []},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    assert client.get_payment_methods("123") == {"payment_methods": []}
    body = json.loads(responses.calls[0].request.body)
    # exact request SupportedPaymentProviderConstant builds in APK 26.10.0
    assert body == {
        "supported_types": [
            {
                "provider": "ADYEN",
                "payment_types": [
                    "CREDITCARD",
                    "SOFORT",
                    "IDEAL",
                    "PAYPAL",
                    "BCMCMOBILE",
                    "BCMCCARD",
                    "VIPPS",
                    "TWINT",
                    "MBWAY",
                    "BLIK",
                    "CASH_APP_PAY",
                    "GOOGLEPAY",
                ],
            },
            {"provider": "CHARITY", "payment_types": ["CHARITY"]},
            {"provider": "SATISPAY", "payment_types": ["SATISPAY"]},
            {"provider": "EDENRED", "payment_types": ["EDENRED"]},
        ]
    }


@responses.activate
def test_get_vouchers():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "voucher/v4/active"),
        json={"vouchers": []},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    assert client.get_vouchers() == {"vouchers": []}


@responses.activate
def test_pay_order_posts_to_v8():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "order/v8/o1/pay"),
        json={"payment_id": "p1", "state": "PENDING"},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    result = client.pay_order("o1", {"authorization": {"payment_provider": "ADYEN"}})
    assert result["payment_id"] == "p1"


@responses.activate
def test_pay_order_falls_back_to_v7_on_404():
    _datadome_sdk()
    responses.add(responses.POST, urljoin(BASE_URL, "order/v8/o1/pay"), status=404)
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "order/v7/o1/pay"),
        json={"payment_id": "p2", "state": "PENDING"},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    result = client.pay_order("o1", {})
    assert result["payment_id"] == "p2"


@responses.activate
def test_pay_order_error_raises():
    _datadome_sdk()
    responses.add(responses.POST, urljoin(BASE_URL, "order/v8/o1/pay"), status=400, body="bad request")
    responses.add(responses.POST, urljoin(BASE_URL, "order/v7/o1/pay"), status=400, body="bad request")
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    with pytest.raises(TgtgAPIError):
        client.pay_order("o1", {})


@responses.activate
def test_get_payment_status():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "payment/v4/p1"),
        json={"payment_id": "p1", "state": "PENDING"},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    assert client.get_payment_status("p1") == {"payment_id": "p1", "state": "PENDING"}


@responses.activate
def test_create_payment_for_order():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "payment/v4/order/o1"),
        json={"payments": [{"payment_id": "p9", "state": "CREATED"}]},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    result = client.create_payment("o1")
    assert result["payments"][0]["payment_id"] == "p9"


@responses.activate
def test_payment_biometrics():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "payment/v4/p1/biometrics"),
        json={"biometrics_protected_secret": "sec", "saved_payment_method_token": "tok", "payment_id": "p1"},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    result = client.payment_biometrics("p1")
    assert result["saved_payment_method_token"] == "tok"


@responses.activate
def test_get_order_status():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "order/v8/o1/status"),
        json={"state": "PAYMENT_PENDING"},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    assert client.get_order_status("o1") == {"state": "PAYMENT_PENDING"}


@responses.activate
def test_get_order_detail():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, "order/v8/o7"),
        json={"order": {"id": "o7", "total_price": {"currency": "AUD", "decimals": 2, "minor_units": 850}}},
        status=200,
    )
    client = TgtgClient(
        email="test@example.com",
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    assert client.get_order_detail("o7") == {
        "id": "o7",
        "total_price": {"currency": "AUD", "decimals": 2, "minor_units": 850},
    }
    assert responses.calls[0].request.method == "POST"


@responses.activate
def test_post_interstitial_sets_captcha_state_once(mocker: MockerFixture):
    _datadome_sdk()
    warn = mocker.patch("tgtg_scanner.tgtg_client.log.warning")
    url = urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT)
    for _ in range(2):
        responses.add(
            responses.POST,
            url,
            status=403,
            body='{"url":"https://geo.captcha-delivery.com/interstitial/abc"}',
        )
    client = TgtgClient(
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]

    with pytest.raises(TgtgAPIError):
        client.get_favorites()
    assert client.captcha is not None
    assert "captcha-delivery.com" in client.captcha.url
    first_seen = client.captcha.first_seen
    assert warn.call_count == 1

    with pytest.raises(TgtgAPIError):
        client.get_favorites()
    assert client.captcha.first_seen == first_seen  # same episode - not reset
    assert warn.call_count == 1  # warning fires once per episode, not per call


@responses.activate
def test_post_success_clears_captcha_state():
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT),
        json={"mobile_bucket": {"items": []}},
        status=200,
    )
    client = TgtgClient(
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    client.captcha = CaptchaChallenge(url="https://geo.captcha-delivery.com/x", first_seen=datetime.now(timezone.utc))

    assert client.get_favorites() == []
    assert client.captcha is None


@responses.activate
def test_post_error_keeps_captcha_state():
    """A failed non-interstitial response must not reset the pending episode."""
    _datadome_sdk()
    responses.add(
        responses.POST,
        urljoin(BASE_URL, tgtg.API_BUCKET_ENDPOINT),
        status=500,
        body="boom",
    )
    client = TgtgClient(
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.login = lambda: None  # type: ignore[method-assign]
    client.captcha = CaptchaChallenge(url="https://geo.captcha-delivery.com/x", first_seen=datetime.now(timezone.utc))

    with pytest.raises(TgtgAPIError):
        client.get_favorites()
    assert client.captcha is not None  # still pending - episode not reset


def test_apply_datadome_sets_session_cookie():
    client = TgtgClient(
        access_token="at",
        refresh_token="rt",
        cookie=normalize_cookie("dd"),
        user_agent="TGTG/test",
    )
    client.apply_datadome("datadome=newtok; Path=/")
    assert client.cookie == "datadome=newtok"
    assert any(c.name == "datadome" and c.value == "newtok" for c in client.session.cookies)
