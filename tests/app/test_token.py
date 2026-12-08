import pytest

from linkcast.app import Config
from linkcast.token import token_matches, validate_token


def test_accepts_a_long_token():
    assert validate_token("a" * 32) == "a" * 32


@pytest.mark.parametrize("value", [None, "", "short", "a" * 31])
def test_refuses_a_short_or_missing_token(value):
    with pytest.raises(ValueError):
        validate_token(value)


def test_error_message_does_not_contain_the_token():
    with pytest.raises(ValueError) as error:
        validate_token("secret-short")
    assert "secret-short" not in str(error.value)


def test_matches_only_the_same_token():
    assert token_matches("a" * 40, "a" * 40)
    assert not token_matches("a" * 39 + "b", "a" * 40)
    assert not token_matches("", "a" * 40)


def test_non_ascii_candidate_does_not_raise():
    assert not token_matches("\N{LATIN SMALL LETTER E WITH ACUTE}" * 40, "a" * 40)


ENV = {"FEED_TOKEN": "x" * 32, "AUDIO_BUCKET": "b", "AUDIO_PREFIX": "dev/", "FEED_TITLE": "T"}


def test_service_refuses_to_start_with_a_short_token():
    with pytest.raises(ValueError, match="FEED_TOKEN"):
        Config.from_env({**ENV, "FEED_TOKEN": "x" * 31})


def test_config_defaults_and_values():
    config = Config.from_env(ENV)
    assert (config.audio_prefix, config.feed_title, config.port) == ("dev/", "T", 8080)
    config = Config.from_env(
        {**ENV, "AUDIO_PREFIX": "prod/", "FEED_TITLE": "LinkCast", "PORT": "9000"}
    )
    assert (config.audio_prefix, config.feed_title, config.port) == ("prod/", "LinkCast", 9000)


def test_config_requires_a_bucket():
    with pytest.raises(ValueError, match="AUDIO_BUCKET"):
        Config.from_env({**ENV, "AUDIO_BUCKET": ""})


@pytest.mark.parametrize("value", [None, "", "dev", "prod", "test/", "eps/", "dev/x/", "/dev/"])
def test_config_requires_the_folder_of_an_environment(value):
    environ = {**ENV, "AUDIO_PREFIX": value}
    if value is None:
        del environ["AUDIO_PREFIX"]
    with pytest.raises(ValueError, match="AUDIO_PREFIX"):
        Config.from_env(environ)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_config_requires_a_feed_title(value):
    environ = {**ENV, "FEED_TITLE": value}
    if value is None:
        del environ["FEED_TITLE"]
    with pytest.raises(ValueError, match="FEED_TITLE"):
        Config.from_env(environ)


def test_prefix_extension_and_case_change_do_not_match():
    expected = "AbCdEf" * 7
    assert token_matches(expected, expected)
    assert not token_matches(expected[:-1], expected)
    assert not token_matches(expected + "x", expected)
    assert not token_matches(expected.lower(), expected)
    assert not token_matches(expected.swapcase(), expected)
