import asyncio
import sys
from uuid import UUID

import typer

from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.secrets import ProviderSecretError, ProviderSecretService
from logwarden.users.enums import UserRole
from logwarden.users.exceptions import UsernameTakenError
from logwarden.users.schemas import UserCreate


app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

@app.callback()
def main():
    """Manage LogWarden"""

async def _create_admin(data: UserCreate) -> None:
    from logwarden.auth.dependencies import get_password_service
    from logwarden.db.database import engine, session_factory
    from logwarden.users.dependencies import (
        get_user_repository,
        get_user_service,
    )

    try:
        async with session_factory() as session:
            service = get_user_service(
                repository = get_user_repository(session),
                password_service = get_password_service()
            )

            await service.create_user(
                data,
                role = UserRole.ADMIN,
            )

    finally:
        await engine.dispose()

@app.command("create-admin")
def create_admin():
    """Create administrator."""
    username = typer.prompt("Username")
    password = typer.prompt(
        "Password",
        hide_input = True,
        confirmation_prompt = True,
    )

    try:
        data = UserCreate(
            username = username,
            password = password,
        )
    except ValidationError as exc:
        for error in exc.errors(include_input = False):
            typer.echo(
                f"{error['loc'][0]}: {error['msg']}",
                err = True,
            )
        raise typer.Exit(code = 2) from None

    factory = (
        asyncio.SelectorEventLoop
        if sys.platform == "win32"
        else None
    )

    try:
        asyncio.run(
            _create_admin(data),
            loop_factory = factory
        )
    except UsernameTakenError:
        typer.echo(
            "Username already taken.",
            err = True,
        )
        raise typer.Exit(code = 1) from None
    except SQLAlchemyError:
        typer.echo(
            "Database connection/migration error",
            err = True,
        )
        raise typer.Exit(code = 1) from None

    typer.echo(
        f"Admin {data.username} created successfully."
    )


async def _change_provider_key(provider_id: UUID, api_key: SecretStr | None) -> None:
    from logwarden.db.database import engine, session_factory, settings

    try:
        async with session_factory.begin() as session:
            service = ProviderSecretService(ProviderRepository(session), settings.provider_encryption_key)
            if api_key is None:
                await service.clear_api_key(provider_id)
            else:
                await service.set_api_key(provider_id, api_key)
    finally:
        await engine.dispose()


def _run_provider_key_change(provider_id: UUID, api_key: SecretStr | None) -> None:
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    try:
        asyncio.run(_change_provider_key(provider_id, api_key), loop_factory=factory)
    except ProviderSecretError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    except (SQLAlchemyError, ValidationError):
        typer.echo("Database or configuration error", err=True)
        raise typer.Exit(code=1) from None


@app.command("set-provider-key", help="Store or replace an encrypted provider API key.")
def set_provider_key(provider_id: UUID):
    key = SecretStr(typer.prompt("Provider API key", hide_input=True, confirmation_prompt=True))
    _run_provider_key_change(provider_id, key)
    typer.echo("Provider API key saved.")


@app.command("clear-provider-key", help="Remove a stored provider key. Environment credentials may still apply.")
def clear_provider_key(provider_id: UUID):
    typer.confirm("Remove the stored key? Environment credentials may still apply.", abort=True)
    _run_provider_key_change(provider_id, None)
    typer.echo("Stored provider API key removed.")


if __name__ == "__main__":
    app()
