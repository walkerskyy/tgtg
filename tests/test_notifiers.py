import asyncio
import json
import logging
import platform
from datetime import datetime
from queue import Queue
from time import sleep
from unittest.mock import AsyncMock, MagicMock

import pytest
import responses
from pytest_mock.plugin import MockerFixture
from telegram import Chat, InlineKeyboardMarkup, Message, Update
from telegram.error import TimedOut

from tgtg_scanner.captcha import CaptchaChallengeAlert, CaptchaExchange, CaptchaStatusAck
from tgtg_scanner.errors import AppriseConfigurationError
from tgtg_scanner.models import Config, Cron, Favorites, Item, Reservations
from tgtg_scanner.notifiers import Notifier, Notifiers
from tgtg_scanner.notifiers.apprise import Apprise
from tgtg_scanner.notifiers.console import Console
from tgtg_scanner.notifiers.discord import Discord
from tgtg_scanner.notifiers.ifttt import IFTTT
from tgtg_scanner.notifiers.ntfy import Ntfy
from tgtg_scanner.notifiers.script import Script
from tgtg_scanner.notifiers.smtp import SMTP
from tgtg_scanner.notifiers.telegram import Telegram
from tgtg_scanner.notifiers.webhook import WebHook

SYS_PLATFORM = platform.system()
IS_WINDOWS = SYS_PLATFORM.lower() in {"windows", "cygwin"}


@pytest.fixture
def reservations() -> Reservations:
    return MagicMock()


@pytest.fixture
def favorites() -> Favorites:
    return MagicMock()


@responses.activate
def test_webhook_json(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.webhook.enabled = True
    config.webhook.method = "POST"
    config.webhook.url = "https://api.example.com"
    config.webhook.type = "application/json"
    config.webhook.headers = {"Accept": "json"}
    config.webhook.cron = Cron()
    config.webhook.body = (
        '{"content": "${{items_available}} panier(s) disponible(s) à ${{price}} € \nÀ récupérer ${{pickupdate}}'
        '\nhttps://toogoodtogo.com/item/${{item_id}}", "username": "${{display_name}}"}'
    )
    responses.add(responses.POST, "https://api.example.com", status=200)

    webhook = WebHook(config, reservations, favorites)
    webhook.start()
    webhook.send(test_item)
    webhook.stop()

    request = responses.calls[0].request
    assert isinstance(request.body, (str, bytes))
    body = json.loads(request.body)

    assert request.headers.get("Accept") == "json"
    assert request.headers.get("Content-Type") == "application/json"
    assert body == {
        "content": (
            f"{test_item.items_available} panier(s) disponible(s) à {test_item.price} € \nÀ récupérer {test_item.pickupdate}"
            f"\nhttps://toogoodtogo.com/item/{test_item.item_id}"
        ),
        "username": f"{test_item.display_name}",
    }


@responses.activate
def test_webhook_text(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.webhook.enabled = True
    config.webhook.method = "POST"
    config.webhook.url = "https://api.example.com"
    config.webhook.type = "text/plain"
    config.webhook.headers = {"Accept": "json"}
    config.webhook.cron = Cron()
    config.webhook.body = (
        "${{items_available}} panier(s) disponible(s) à ${{price}} € \n"
        "À récupérer ${{pickupdate}}\nhttps://toogoodtogo.com/item/${{item_id}}"
    )
    responses.add(responses.POST, "https://api.example.com", status=200)

    webhook = WebHook(config, reservations, favorites)
    webhook.start()
    webhook.send(test_item)
    webhook.stop()

    request = responses.calls[0].request

    assert request.headers.get("Accept") == "json"
    assert request.headers.get("Content-Type") == "text/plain"
    assert isinstance(request.body, bytes)
    assert request.body.decode("utf-8") == (
        f"{test_item.items_available} panier(s) disponible(s) à {test_item.price} € \n"
        f"À récupérer {test_item.pickupdate}\nhttps://toogoodtogo.com/item/{test_item.item_id}"
    )


@responses.activate
def test_ifttt(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.ifttt.enabled = True
    config.ifttt.event = "tgtg_notification"
    config.ifttt.key = "secret_key"
    config.ifttt.cron = Cron()
    config.ifttt.body = (
        '{"value1": "${{display_name}}", "value2": ${{items_available}}, '
        '"value3": "https://share.toogoodtogo.com/item/${{item_id}}"}'
    )
    responses.add(
        responses.POST,
        f"https://maker.ifttt.com/trigger/{config.ifttt.event}/with/key/{config.ifttt.key}",
        body="Congratulations! You've fired the tgtg_notification event",
        content_type="text/plain",
        status=200,
    )

    ifttt = IFTTT(config, reservations, favorites)
    ifttt.start()
    ifttt.send(test_item)
    ifttt.stop()

    request = responses.calls[0].request
    assert isinstance(request.body, (str, bytes))
    body = json.loads(request.body)

    assert request.headers.get("Content-Type") == "application/json"
    assert body == {
        "value1": test_item.display_name,
        "value2": test_item.items_available,
        "value3": f"https://share.toogoodtogo.com/item/{test_item.item_id}",
    }


@responses.activate
def test_ntfy(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.ntfy.enabled = True
    config.ntfy.server = "https://ntfy.sh"
    config.ntfy.topic = "tgtg_test"
    config.ntfy.title = "New Items - ${{display_name}}"
    config.ntfy.cron = Cron()
    config.ntfy.body = "${{display_name}} - New Amount: ${{items_available}} - https://share.toogoodtogo.com/item/${{item_id}}"
    responses.add(
        responses.POST,
        f"{config.ntfy.server}/{config.ntfy.topic}",
        status=200,
    )

    ntfy = Ntfy(config, reservations, favorites)
    ntfy.start()
    ntfy.send(test_item)
    ntfy.stop()

    request = responses.calls[0].request

    assert request.url == (f"{config.ntfy.server}/{config.ntfy.topic}")
    message = request.headers.get("X-Message")
    title = request.headers.get("X-Title")
    assert isinstance(message, bytes)
    assert isinstance(title, bytes)
    assert message.decode("utf-8") == (
        f"{test_item.display_name} - New Amount: {test_item.items_available} - "
        f"https://share.toogoodtogo.com/item/{test_item.item_id}"
    )
    assert title.decode("utf-8") == (f"New Items - {test_item.display_name}")


@responses.activate
def test_apprise(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.apprise.enabled = True
    config.apprise.url = "ntfy://tgtg_test"
    config.apprise.title = "New Items - ${{display_name}}"
    config.apprise.cron = Cron()
    config.apprise.body = "${{display_name}} - New Amount: ${{items_available}} - https://share.toogoodtogo.com/item/${{item_id}}"
    responses.add(responses.POST, "https://ntfy.sh/", status=200)

    apprise = Apprise(config, reservations, favorites)
    apprise.start()
    apprise.send(test_item)
    apprise.stop()

    request = responses.calls[0].request
    assert isinstance(request.body, (str, bytes))
    body = json.loads(request.body)

    assert request.url == "https://ntfy.sh/"
    assert body.get("topic") == "tgtg_test"
    assert body.get("message") == (
        f"{test_item.display_name} - New Amount: {test_item.items_available} - "
        f"https://share.toogoodtogo.com/item/{test_item.item_id}"
    )


@responses.activate
def test_apprise_reports_failed_delivery(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.apprise.enabled = True
    config.apprise.url = "ntfy://tgtg_test"
    responses.add(responses.POST, "https://ntfy.sh/", status=400)
    notifier = Apprise(config, reservations, favorites)

    with pytest.raises(RuntimeError, match="delivery failed"):
        notifier._send(test_item)


def test_apprise_rejects_invalid_url(test_item: Item, reservations: Reservations, favorites: Favorites):
    config = Config()
    config.apprise.enabled = True
    config.apprise.url = "unknown-service://invalid"
    notifier = Apprise(config, reservations, favorites)

    with pytest.raises(AppriseConfigurationError, match="Invalid Apprise notification URL"):
        notifier._send(test_item)


def test_console(
    test_item: Item,
    reservations: Reservations,
    favorites: Favorites,
    capsys: pytest.CaptureFixture,
):
    config = Config()
    config.console.enabled = True
    config.console.cron = Cron()
    config.console.body = "${{display_name}} - new amount: ${{items_available}}"

    console = Console(config, reservations, favorites)
    console.start()
    console.send(test_item)
    sleep(0.5)
    captured = capsys.readouterr()
    console.stop()

    assert captured.out.rstrip() == f"{test_item.display_name} - new amount: {test_item.items_available}"


def test_console_reservation_auth_url(
    reservations: Reservations,
    favorites: Favorites,
    capsys: pytest.CaptureFixture,
):
    from tgtg_scanner.models.reservations import PAYMENT_ACTION_REQUIRED, Reservation

    config = Config()
    config.console.enabled = True
    config.console.cron = Cron()
    console = Console(config, reservations, favorites)

    console._send(
        Reservation(
            item_id="i",
            amount=1,
            display_name="Bakery",
            status=PAYMENT_ACTION_REQUIRED,
            auth_url="https://bank.example/3ds",
        )
    )
    assert "https://bank.example/3ds" in capsys.readouterr().out

    console._send(Reservation(item_id="i", amount=1, display_name="Bakery", status="reserved"))
    assert "Bank verification" not in capsys.readouterr().out


def test_console_reservation_user_blocked_auth_url(
    reservations: Reservations,
    favorites: Favorites,
    capsys: pytest.CaptureFixture,
):
    from tgtg_scanner.models.reservations import USER_BLOCKED, Reservation

    config = Config()
    config.console.enabled = True
    config.console.cron = Cron()
    console = Console(config, reservations, favorites)

    console._send(
        Reservation(
            item_id="i",
            amount=1,
            display_name="Bakery",
            status=USER_BLOCKED,
            auth_url="https://bank.example/verify",
        )
    )
    assert "https://bank.example/verify" in capsys.readouterr().out

    console._send(Reservation(item_id="i", amount=1, display_name="Bakery", status=USER_BLOCKED))
    assert "verify" not in capsys.readouterr().out


def test_console_reservation_payment_failed_skips_bank_link(
    reservations: Reservations,
    favorites: Favorites,
    capsys: pytest.CaptureFixture,
):
    from tgtg_scanner.models.reservations import PAYMENT_FAILED, Reservation

    config = Config()
    config.console.enabled = True
    config.console.cron = Cron()
    console = Console(config, reservations, favorites)

    console._send(
        Reservation(
            item_id="i",
            amount=1,
            display_name="Bakery",
            status=PAYMENT_FAILED,
            auth_url="https://bank.example/3ds",
        )
    )
    captured = capsys.readouterr()
    assert "Bank verification" not in captured.out
    assert "https://bank.example/3ds" not in captured.out


def test_script(
    test_item: Item,
    reservations: Reservations,
    favorites: Favorites,
    capfdbinary: pytest.CaptureFixture,
):
    config = Config()
    config.script.enabled = True
    config.script.cron = Cron()
    config.script.command = "echo ${{display_name}}"

    script = Script(config, reservations, favorites)
    script.start()
    script.send(test_item)
    sleep(0.5)
    captured = capfdbinary.readouterr()
    script.stop()

    encoding = "cp1252" if IS_WINDOWS else "utf-8"
    assert captured.out.decode(encoding).rstrip() == test_item.display_name


def test_smtp(test_item: Item, reservations: Reservations, favorites: Favorites, mocker: MockerFixture):
    mock_SMTP = mocker.MagicMock(name="tgtg_scanner.notifiers.smtp.smtplib.SMTP")
    mocker.patch("tgtg_scanner.notifiers.smtp.smtplib.SMTP", new=mock_SMTP)
    mock_SMTP.return_value.noop.return_value = (250, "OK")

    config = Config()
    config.smtp.enabled = True
    config.smtp.cron = Cron()
    config.smtp.host = "localhost"
    config.smtp.port = 25
    config.smtp.use_tls = False
    config.smtp.use_ssl = False
    config.smtp.sender = "user@example.com"
    config.smtp.recipients = ["user@example.com"]
    config.smtp.subject = "New Magic Bags"
    config.smtp.body = "<b>Á ê</b> </br>Amount: ${{items_available}}"

    smtp = SMTP(config, reservations, favorites)
    smtp.start()
    smtp.send(test_item)
    smtp.stop()

    assert mock_SMTP.call_count == 1
    assert mock_SMTP.return_value.sendmail.call_count == 1
    call_args = mock_SMTP.return_value.sendmail.call_args_list[0][0]
    assert call_args[0] == "user@example.com"
    assert call_args[1] == ["user@example.com"]
    body = call_args[2].split("\n")
    assert body[0].startswith("Content-Type: multipart/alternative;")
    assert body[2] == "From: user@example.com"
    assert body[3] == "To: user@example.com"
    assert body[4] == "Subject: New Magic Bags"
    assert body[8] == 'Content-Type: text/html; charset="utf-8"'
    assert body[12] == f"<b>=C3=81 =C3=AA</b> </br>Amount: {test_item.items_available}"


@pytest.fixture
def mocked_telegram(mocker: MockerFixture):
    mocker.patch(
        "telegram.Bot.get_me",
        return_value=MagicMock(username="test_bot"),
    )
    mocker.patch(
        "telegram.ext.Application.initialize",
        return_value=None,
    )
    mocker.patch(
        "telegram.ext.Updater.start_polling",
        return_value=None,
    )
    mocker.patch(
        "telegram.ext.ExtBot.set_my_commands",
        return_value=True,
    )
    mocker.patch(
        "telegram.ext.Application.start",
        return_value=None,
    )
    mocker.patch(
        "telegram.ext.Updater.stop",
        return_value=None,
    )
    mocker.patch(
        "telegram.ext.Application.stop",
        return_value=None,
    )
    mocker.patch(
        "telegram.ext.Application.shutdown",
        return_value=None,
    )
    mocker.patch(
        "telegram.Bot.send_message",
        return_value=None,
    )
    return mocker


def test_telegram(test_item: Item, reservations: Reservations, favorites: Favorites, mocked_telegram):
    config = Config()
    config.telegram.enabled = True
    config.telegram.token = "1234567890:ABCDEF"
    config.telegram.cron = Cron()
    config.telegram.chat_ids = ["123456"]
    config.telegram.disable_commands = False
    config.telegram.body = "New Magic Bags: ${{items_available}}"
    config.telegram.image = None

    telegram = Telegram(config, reservations, favorites)
    telegram.start()
    telegram.send(test_item)
    sleep(0.5)
    assert telegram.thread.is_alive()
    telegram.stop()
    assert not telegram.thread.is_alive()


def test_telegram_survives_startup_timeout(
    test_item: Item, reservations: Reservations, favorites: Favorites, mocked_telegram: MockerFixture
):
    """A transient timeout in the non-essential set_my_commands call must not kill the notifier thread.

    Reproduces a crash on a flaky connection where set_my_commands([]) raised
    TimedOut during thread startup, killing the thread before any notification
    could be sent.
    """
    mocked_telegram.patch("telegram.ext.ExtBot.set_my_commands", side_effect=TimedOut("Simulated startup timeout"))
    send_message = mocked_telegram.patch("telegram.Bot.send_message", return_value=None)

    config = Config()
    config.telegram.enabled = True
    config.telegram.token = "1234567890:ABCDEF"
    config.telegram.cron = Cron()
    config.telegram.chat_ids = ["123456"]
    config.telegram.disable_commands = False
    config.telegram.body = "New Magic Bags: ${{items_available}}"
    config.telegram.image = None

    telegram = Telegram(config, reservations, favorites)
    telegram.start()
    telegram.send(test_item)
    sleep(1)
    assert telegram.thread.is_alive()
    send_message.assert_called_once()
    telegram.stop()
    assert not telegram.thread.is_alive()


def _telegram_enabled_config() -> Config:
    config = Config()
    config.telegram.enabled = True
    config.telegram.token = "1234567890:ABCDEF"
    config.telegram.cron = Cron()
    config.telegram.chat_ids = ["123456"]
    config.telegram.disable_commands = False
    config.telegram.body = "New Magic Bags: ${{items_available}}"
    config.telegram.image = None
    return config


def test_telegram_startup_get_me_timeout_retries(
    reservations: Reservations, favorites: Favorites, mocked_telegram: MockerFixture
):
    """A transient timeout on the startup get_me() check must not abort scanner startup."""
    mocked_telegram.patch("tgtg_scanner.notifiers.telegram.sleep")
    mocked_telegram.patch(
        "telegram.Bot.get_me",
        side_effect=[TimedOut("Timed out"), MagicMock(username="test_bot")],
    )

    config = _telegram_enabled_config()
    telegram = Telegram(config, reservations, favorites)  # must not raise
    assert telegram.enabled


def test_telegram_startup_get_me_persistent_timeout_raises(
    reservations: Reservations, favorites: Favorites, mocked_telegram: MockerFixture
):
    """After retries are exhausted a persistent Telegram failure is still a config error."""
    from tgtg_scanner.errors import TelegramConfigurationError

    mocked_telegram.patch("tgtg_scanner.notifiers.telegram.sleep")
    mocked_telegram.patch("telegram.Bot.get_me", side_effect=TimedOut("Timed out"))

    config = _telegram_enabled_config()
    with pytest.raises(TelegramConfigurationError):
        Telegram(config, reservations, favorites)


def test_reservation_text_payment_failed():
    from tgtg_scanner.models.reservations import PAYMENT_ACTION_REQUIRED, PAYMENT_FAILED, Reservation

    text = Telegram._reservation_text(Reservation("123", 1, "Bakery Bag", status=PAYMENT_FAILED))
    assert "PAYMENT FAILED" in text
    assert "TGTG app" in text
    assert "auto-retry" in text
    text2 = Telegram._reservation_text(Reservation("123", 1, "Bakery Bag", status=PAYMENT_ACTION_REQUIRED))
    assert "verification" in text2.lower()
    assert "TGTG app" in text2


def test_telegram_reservation_reply_markup_reaches_send_message(
    reservations: Reservations, favorites: Favorites, mocked_telegram: MockerFixture
):
    from tgtg_scanner.models.reservations import PAYMENT_ACTION_REQUIRED, Reservation

    send_message = mocked_telegram.patch("telegram.Bot.send_message", return_value=None)

    telegram = Telegram(_telegram_enabled_config(), reservations, favorites)
    telegram.start()
    telegram.send(
        Reservation(
            item_id="i",
            amount=1,
            display_name="Bakery",
            status=PAYMENT_ACTION_REQUIRED,
            auth_url="https://bank.example/3ds",
        )
    )
    sleep(1)
    telegram.stop()

    assert send_message.call_count == 1
    reply_markup = send_message.call_args.kwargs["reply_markup"]
    assert isinstance(reply_markup, InlineKeyboardMarkup)
    assert reply_markup.inline_keyboard[0][0].url == "https://bank.example/3ds"


@pytest.fixture
def mocked_discord(mocker: MockerFixture):
    mocker.patch(
        "discord.ext.commands.Bot.login",
        return_value=None,
    )
    mocker.patch(
        "discord.ext.commands.Bot.start",
        return_value=None,
    )
    mocker.patch(
        "discord.ext.commands.Bot.command",
        return_value=MagicMock(),
    )
    mocker.patch(
        "discord.ext.commands.Bot.event",
        return_value=MagicMock(),
    )
    mocker.patch(
        "discord.ext.commands.Bot.dispatch",
        return_value=None,
    )
    mocker.patch(
        "aiohttp.BaseConnector.close",
        return_value=None,
    )
    return mocker


def test_discord(test_item: Item, reservations: Reservations, favorites: Favorites, mocked_discord):
    config = Config()
    config.discord.enabled = True
    config.discord.channel = 123456789012345678
    config.discord.token = "ABCDEFGHIJKLMNOPQRSTUVWXYZ.123456.ABCDEFGHIJKLMNOPQRSTUVWXYZABCDEFGHIJKL"

    discord = Discord(config, reservations, favorites)
    discord.start()
    discord.send(test_item)
    sleep(0.5)
    discord.stop()


def test_notifiers_get_returns_matching_instance(
    reservations: Reservations, favorites: Favorites, mocked_telegram: MockerFixture
):
    notifiers = Notifiers(_telegram_enabled_config(), reservations, favorites)

    assert isinstance(notifiers.get(Telegram), Telegram)


def test_notifiers_get_unknown_class_returns_none(reservations: Reservations, favorites: Favorites):
    class _Unregistered(Notifier):
        def _send(self, item):
            return None

        def __repr__(self):
            return "unregistered"

    notifiers = Notifiers(Config(), reservations, favorites)

    assert notifiers.get(_Unregistered) is None  # type: ignore[type-abstract]


CAPTCHA_URL = "https://geo.captcha-delivery.com/interstitial/tg"


def _captcha_telegram() -> Telegram:
    """Bare Telegram instance wired for captcha payload tests (no network)."""
    telegram = object.__new__(Telegram)
    telegram.queue = Queue()
    telegram.chat_ids = ["123456"]
    telegram.retries = 0
    telegram.enabled = True
    telegram.captcha_exchange = CaptchaExchange()
    telegram.application = MagicMock()
    sent = MagicMock()
    sent.message_id = 555
    telegram.application.bot.send_message = AsyncMock(return_value=sent)
    return telegram


def test_send_captcha_alert_enqueues_payload():
    telegram = _captcha_telegram()

    telegram.send_captcha_alert(CAPTCHA_URL)

    payload = telegram.queue.get_nowait()
    assert isinstance(payload, CaptchaChallengeAlert)
    assert payload.url == CAPTCHA_URL


def test_send_captcha_status_ack_enqueues_payload():
    telegram = _captcha_telegram()

    telegram.send_captcha_status_ack("Cookie rejected", button_url=CAPTCHA_URL)

    payload = telegram.queue.get_nowait()
    assert isinstance(payload, CaptchaStatusAck)
    assert payload.text == "Cookie rejected"
    assert payload.button_url == CAPTCHA_URL


def test_captcha_challenge_payload_sends_button_and_tracks_message_id():
    telegram = _captcha_telegram()

    asyncio.run(telegram._send_captcha_payload(CaptchaChallengeAlert(CAPTCHA_URL)))

    kwargs = telegram.application.bot.send_message.call_args.kwargs
    assert kwargs["chat_id"] == "123456"
    assert kwargs["reply_markup"].inline_keyboard[0][0].url == CAPTCHA_URL
    assert "captcha" in kwargs["text"]
    assert "reply to this message" in kwargs["text"]
    assert "\\-" in kwargs["text"]  # "detected - open" hyphen escaped
    assert "\\(" in kwargs["text"]  # "(DevTools" paren escaped
    assert telegram.captcha_exchange.message_ids == {("123456", 555)}


def test_captcha_status_ack_payload_without_button_not_tracked():
    telegram = _captcha_telegram()

    asyncio.run(telegram._send_captcha_payload(CaptchaStatusAck("Datadome recovered - scanning resumes")))

    kwargs = telegram.application.bot.send_message.call_args.kwargs
    assert kwargs["reply_markup"] is None
    assert "Datadome recovered" in kwargs["text"]
    assert telegram.captcha_exchange.message_ids == set()


def test_captcha_status_ack_payload_with_button_tracked():
    telegram = _captcha_telegram()

    asyncio.run(telegram._send_captcha_payload(CaptchaStatusAck("Cookie rejected", button_url=CAPTCHA_URL)))

    kwargs = telegram.application.bot.send_message.call_args.kwargs
    assert kwargs["reply_markup"].inline_keyboard[0][0].url == CAPTCHA_URL
    assert telegram.captcha_exchange.message_ids == {("123456", 555)}


def test_captcha_payload_sends_without_exchange_configured():
    telegram = _captcha_telegram()
    telegram.captcha_exchange = None

    asyncio.run(telegram._send_captcha_payload(CaptchaChallengeAlert(CAPTCHA_URL)))

    telegram.application.bot.send_message.assert_called_once()


def test_send_captcha_alert_ignored_when_disabled():
    telegram = _captcha_telegram()
    telegram.enabled = False

    telegram.send_captcha_alert(CAPTCHA_URL)

    assert telegram.queue.empty()


def test_send_captcha_status_ack_ignored_when_disabled():
    telegram = _captcha_telegram()
    telegram.enabled = False

    telegram.send_captcha_status_ack("Datadome recovered - scanning resumes")

    assert telegram.queue.empty()


def test_captcha_tracking_records_each_chat_message_id():
    telegram = _captcha_telegram()
    telegram.chat_ids = ["1", "2"]
    first, second = MagicMock(), MagicMock()
    first.message_id = 555
    second.message_id = 556
    telegram.application.bot.send_message = AsyncMock(side_effect=[first, second])

    asyncio.run(telegram._send_captcha_payload(CaptchaChallengeAlert(CAPTCHA_URL)))

    assert telegram.captcha_exchange.message_ids == {("1", 555), ("2", 556)}


def test_captcha_tracking_survives_retry_recursion():
    telegram = _captcha_telegram()
    sent = MagicMock()
    sent.message_id = 777
    telegram.application.bot.send_message = AsyncMock(side_effect=[TimedOut("timeout"), sent])

    asyncio.run(telegram._send_captcha_payload(CaptchaChallengeAlert(CAPTCHA_URL)))

    assert telegram.captcha_exchange.message_ids == {("123456", 777)}


def _captcha_reply_setup(
    text: str,
    reply_to_id: int = 555,
    chat_id: int = 123456,
    bot_id: int = 777,
    reply_from_id: int | None = None,
):
    telegram = object.__new__(Telegram)
    telegram.chat_ids = ["123456"]
    telegram.captcha_exchange = CaptchaExchange()
    telegram.captcha_exchange.should_alert(CAPTCHA_URL)
    telegram.captcha_exchange.record_message_id("123456", 555)
    update = MagicMock()
    update.message.chat.id = chat_id
    update.effective_chat.id = chat_id
    update.message.text = text
    update.message.reply_text = AsyncMock()
    update.message.reply_to_message.message_id = reply_to_id
    update.message.reply_to_message.from_user.id = reply_from_id if reply_from_id is not None else bot_id
    update.effective_message = update.message
    context = MagicMock()
    context.bot.id = bot_id
    return telegram, update, context


def test_captcha_reply_wrapped_cookie_queued():
    telegram, update, context = _captcha_reply_setup("datadome=cookie123; Path=/")

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() == "cookie123"
    update.message.reply_text.assert_called_once_with("Checking the datadome cookie...")


def test_captcha_reply_bare_cookie_queued():
    telegram, update, context = _captcha_reply_setup("cookie123")

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() == "cookie123"


def test_captcha_reply_invalid_value_rejected():
    telegram, update, context = _captcha_reply_setup("bad\x00cookie")

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    text = update.message.reply_text.call_args[0][0]
    assert "datadome cookie value" in text
    update.message.reply_text.assert_called_once()


def test_captcha_reply_ignores_untracked_message():
    telegram, update, context = _captcha_reply_setup("cookie123", reply_to_id=999)

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    update.message.reply_text.assert_not_called()


def test_captcha_reply_ignores_foreign_bot_message():
    telegram, update, context = _captcha_reply_setup("cookie123", reply_from_id=888, bot_id=777)

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    update.message.reply_text.assert_not_called()


def test_captcha_reply_ignores_unauthorized_chat():
    telegram, update, context = _captcha_reply_setup("cookie123", chat_id=999)

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    update.message.reply_text.assert_not_called()


def test_captcha_reply_ignores_without_active_alert():
    telegram, update, context = _captcha_reply_setup("cookie123")
    telegram.captcha_exchange.clear()

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    update.message.reply_text.assert_not_called()


def test_captcha_reply_never_logs_cookie(caplog):
    telegram, update, context = _captcha_reply_setup("s3cretcookie")

    with caplog.at_level(logging.DEBUG, logger="tgtg"):
        asyncio.run(telegram._captcha_reply_handler(update, context))

    assert "s3cretcookie" not in caplog.text


def test_captcha_reply_handler_registered_after_url_handler():
    telegram = object.__new__(Telegram)
    callbacks = [getattr(handler, "callback", None) for handler in telegram._handlers]

    assert telegram._captcha_reply_handler in callbacks
    assert callbacks.index(telegram._captcha_reply_handler) > callbacks.index(telegram._url_handler)


def test_captcha_reply_edited_message_queued():
    telegram, _, context = _captcha_reply_setup("cookie123")
    update = MagicMock()
    update.message = None
    update.edited_message = MagicMock()
    update.edited_message.chat.id = 123456
    update.edited_message.text = "cookie123"
    update.edited_message.reply_text = AsyncMock()
    update.edited_message.reply_to_message.message_id = 555
    update.edited_message.reply_to_message.from_user.id = 777
    # MagicMock does not emulate PTB's Update.effective_message property (message or edited_message)
    update.effective_message = update.edited_message
    update.effective_chat = update.edited_message.chat
    update.update_id = 42

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() == "cookie123"
    update.edited_message.reply_text.assert_called_once_with("Checking the datadome cookie...")


def test_error_handler_does_not_log_update_content(caplog):
    telegram = object.__new__(Telegram)
    update = Update(
        update_id=42,
        message=Message(
            message_id=1,
            date=datetime.now(),
            chat=Chat(id=123456, type="private"),
            text="s3cretcookie",
        ),
    )
    context = MagicMock()
    context.error = Exception("boom")

    with caplog.at_level(logging.WARNING, logger="tgtg"):
        asyncio.run(telegram._error(update, context))

    assert "s3cretcookie" not in caplog.text
    assert "42" in caplog.text  # update id must be logged so the entry stays diagnosable


def test_captcha_reply_ignores_message_id_from_other_chat():
    telegram, update, context = _captcha_reply_setup("cookie123")
    telegram.chat_ids = ["123456", "999"]
    update.message.chat.id = 999  # authorized chat, same numeric message id as tracked in chat 123456

    asyncio.run(telegram._captcha_reply_handler(update, context))

    assert telegram.captcha_exchange.take_cookie() is None
    update.message.reply_text.assert_not_called()
