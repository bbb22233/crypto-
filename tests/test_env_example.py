"""Smoke tests for the checked-in environment template."""

from pathlib import Path


ENV_EXAMPLE = Path(".env.example").read_text(encoding="utf-8")


def test_env_example_lists_runtime_variables():
    for key in (
        "FX_HOST",
        "FX_PORT",
        "FX_API_KEY",
        "FX_DASHBOARD_URL",
        "FX_ALERT_COOLDOWN_MIN",
        "FX_ALERT_TOP_N",
        "DISCORD_WEBHOOK_URL",
        "DISCORD_BOT_TOKEN",
        "DISCORD_APPLICATION_ID",
        "DISCORD_GUILD_ID",
        "DISCORD_ADMIN_USER_IDS",
        "DISCORD_ADMIN_ROLE_IDS",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "DINGTALK_WEBHOOK_URL",
    ):
        assert f"{key}=" in ENV_EXAMPLE


def test_env_example_omits_unused_http_interactions_mode():
    assert "DISCORD_PUBLIC_KEY=" not in ENV_EXAMPLE
    assert "DINGTALK_WEBHOOK=" not in ENV_EXAMPLE


def test_env_example_does_not_request_exchange_private_credentials():
    for key in (
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "OKX_API_KEY",
        "OKX_API_SECRET",
        "OKX_API_PASSPHRASE",
        "BYBIT_API_KEY",
        "BYBIT_API_SECRET",
    ):
        assert f"{key}=" not in ENV_EXAMPLE
