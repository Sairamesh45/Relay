import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings


def production_settings(**overrides: object) -> Settings:
    """Return a minimally valid production configuration for validation tests."""
    values: dict[str, object] = {
        "APP_ENV": "production",
        "DEBUG": False,
        "REDIS_URL": "redis://redis.internal:6379/0",
        "RATE_LIMIT_REDIS_REQUIRED": True,
        "CORS_ORIGINS": ["https://console.example.com"],
        "JWT_SECRET_KEY": "j" * 32,
        "VIRTUAL_KEY_HMAC_SECRET": "h" * 32,
        "CREDENTIAL_ENCRYPTION_KEY": "a" * 64,
        "AUTH_COOKIE_SECURE": True,
        "ENABLE_DEV_AUTH": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_default_settings_load_correctly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that default settings load with expected values when no overrides are given."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    settings = Settings(_env_file=None)
    assert settings.APP_NAME == "Unified AI Gateway"
    assert settings.APP_ENV == "development"
    assert settings.API_V1_PREFIX == "/api/v1"
    assert settings.LOG_LEVEL == "INFO"
    assert "gateway_db" in settings.DATABASE_URL
    assert "6379" in settings.REDIS_URL


def test_environment_variables_override_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that environment variables take precedence over default settings."""
    monkeypatch.setenv("APP_NAME", "Custom AI Gateway")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("API_V1_PREFIX", "/api/v2")

    custom_settings = Settings(_env_file=None)
    assert custom_settings.APP_NAME == "Custom AI Gateway"
    assert custom_settings.APP_ENV == "staging"
    assert custom_settings.LOG_LEVEL == "WARNING"
    assert custom_settings.API_V1_PREFIX == "/api/v2"


def test_boolean_configuration_parsed_correctly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that string representations of booleans ('false', '0', 'true', '1') are parsed accurately."""
    monkeypatch.setenv("DEBUG", "false")
    settings_false = Settings(_env_file=None)
    assert settings_false.DEBUG is False

    monkeypatch.setenv("DEBUG", "1")
    settings_true = Settings(_env_file=None)
    assert settings_true.DEBUG is True

    monkeypatch.setenv("DEBUG", "true")
    settings_true_str = Settings(_env_file=None)
    assert settings_true_str.DEBUG is True


def test_application_configuration_accessible_through_settings_object() -> None:
    """Verify that configuration settings are accessible through the global get_settings() instance."""
    app_settings = get_settings()
    assert hasattr(app_settings, "DATABASE_URL")
    assert hasattr(app_settings, "REDIS_URL")
    assert hasattr(app_settings, "CORS_ORIGINS")
    assert isinstance(app_settings.CORS_ORIGINS, list)
    assert len(app_settings.CORS_ORIGINS) > 0


def test_production_requires_redis_rate_limiting() -> None:
    with pytest.raises(ValidationError, match="RATE_LIMIT_REDIS_REQUIRED"):
        production_settings(RATE_LIMIT_REDIS_REQUIRED=False)


def test_production_crypto_configuration_uses_vault_key_encoding_rules() -> None:
    valid = production_settings(
        CREDENTIAL_ENCRYPTION_KEY="MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        CREDENTIAL_ENCRYPTION_KEY_RING={2: "b" * 64},
        CREDENTIAL_ENCRYPTION_ACTIVE_VERSION=2,
    )
    assert valid.CREDENTIAL_ENCRYPTION_ACTIVE_VERSION == 2

    with pytest.raises(ValidationError, match="CREDENTIAL_ENCRYPTION_KEY must be"):
        production_settings(CREDENTIAL_ENCRYPTION_KEY="not-a-valid-aes-key")

    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        production_settings(JWT_SECRET_KEY="too-short")

    with pytest.raises(ValidationError, match="VIRTUAL_KEY_HMAC_SECRET"):
        production_settings(VIRTUAL_KEY_HMAC_SECRET="too-short")

    with pytest.raises(ValidationError, match="Supabase JWT verification"):
        production_settings(SUPABASE_JWT_SECRET="too-short")

    with pytest.raises(ValidationError, match="CREDENTIAL_ENCRYPTION_KEY_RING"):
        production_settings(CREDENTIAL_ENCRYPTION_KEY_RING="not-json")
