import json

import pytest
from pydantic import ValidationError

from logwarden.users.schemas import UserCreate

VALID_PASSWORD = "MyStrongPassword123!"


def test_valid_user_create():
    user = UserCreate(username="alex_01", password=VALID_PASSWORD)

    assert user.username == "alex_01"
    assert user.password.get_secret_value() == VALID_PASSWORD


@pytest.mark.parametrize("username", ["ab", "Alex", "alex smith", "alex@123", "a" * 65])
def test_invalid_username(username: str):
    with pytest.raises(ValidationError) as exc:
        UserCreate(username=username, password=VALID_PASSWORD)

    assert exc.value.errors()[0]["loc"] == ("username",)


def test_short_password():
    with pytest.raises(ValidationError) as exc:
        UserCreate(username="alex", password="a" * 14)

    assert exc.value.errors()[0]["loc"] == ("password",)


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError) as exc:
        UserCreate.model_validate(
            {"username": "alex", "password": VALID_PASSWORD, "is_active": True}
        )

    error = exc.value.errors()[0]
    assert error["loc"] == ("is_active",)
    assert error["type"] == "extra_forbidden"


def test_password_excluded_from_serialization():
    user = UserCreate(username="alex", password=VALID_PASSWORD)

    assert "password" not in user.model_dump()
    assert "password" not in json.loads(user.model_dump_json())
