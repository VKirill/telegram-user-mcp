"""Account application services: credentials, login, status, dialogs, and info."""
from __future__ import annotations

import getpass
import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from telegram_user_mcp import messaging
from telegram_user_mcp.infrastructure.config import ClientPaths
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.output import emit

from .gateway import AccountGateway
from .models import (
    CodeExpired,
    CodeInvalid,
    PasswordInvalid,
    PasswordNeeded,
    mask_phone,
    normalize_chat_about,
    normalize_chat_username,
    normalize_topic_query,
    validate_api_credentials,
    validate_chat_kind,
    validate_chat_title,
    validate_topics_limit,
)

DEFAULT_CREDENTIAL_KEYS: tuple[str, ...] = ("TG_API_ID", "TG_API_HASH", "TG_PHONE")


def read_secret_file(path: Path) -> dict[str, str | None]:
    """Enforce 0o600 permissions on an existing env secret file and parse it."""
    if path.exists():
        path.chmod(0o600)
        return dict(dotenv_values(path, interpolate=False))
    return {}


def credentials_from_file(private: Path) -> dict[str, str | None]:
    """Read credentials.env from the private directory."""
    return read_secret_file(private / "credentials.env")


def load_credentials(
    private: Path,
    keys: Sequence[str] = DEFAULT_CREDENTIAL_KEYS,
) -> tuple[dict[str, str], dict[str, str]]:
    """Load credentials: credentials.env first; env vars only fill what the file lacks."""
    saved = credentials_from_file(private)
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for key in keys:
        saved_val = saved.get(key)
        env_val = os.environ.get(key)
        if saved_val:
            values[key], sources[key] = saved_val, "file"
        elif env_val:
            values[key], sources[key] = env_val, "environment"
    return values, sources


def ask_credentials(private: Path) -> None:
    """Interactive login: prompt for missing credentials and save with mode 0o600."""
    path = private / "credentials.env"
    saved = read_secret_file(path)
    values = {k: saved.get(k) for k in DEFAULT_CREDENTIAL_KEYS}
    if all(values.values()):
        return
    print(
        "Telegram API credentials: create an app at https://my.telegram.org/apps",
        file=sys.stderr,
    )
    while not (values["TG_API_ID"] or "").isdigit():
        values["TG_API_ID"] = input("api_id (digits): ").strip()
    while not re.fullmatch(r"[0-9a-fA-F]{32}", values["TG_API_HASH"] or ""):
        values["TG_API_HASH"] = getpass.getpass("api_hash (32 characters, hidden): ").strip()
    while not re.fullmatch(r"\+\d{7,15}", values["TG_PHONE"] or ""):
        values["TG_PHONE"] = (
            input("Phone number in international format, e.g. +79991234567: ")
            .strip()
            .replace(" ", "")
        )
    saved.update(values)
    path.write_text("".join(f"{k}={v}\n" for k, v in saved.items() if v))
    path.chmod(0o600)


def consume_login_secret(private: Path, key: str) -> str:
    """Read a single secret from private/login.env and delete the file."""
    path = private / "login.env"
    values = read_secret_file(path)
    value = values.get(key)
    if not value:
        raise UserError(f"Missing {key} in private/login.env (see README: Login)")
    path.unlink()
    return value


def require_api_credentials(paths: ClientPaths) -> tuple[int, str]:
    """Load and validate TG_API_ID and TG_API_HASH for an authorized CLI command."""
    credentials, _ = load_credentials(paths.private_dir, ("TG_API_ID", "TG_API_HASH"))
    return validate_api_credentials(credentials)


def api_credentials(private: Path) -> tuple[int, str]:
    """Load and validate TG_API_ID and TG_API_HASH from a private directory."""
    credentials, _ = load_credentials(private, ("TG_API_ID", "TG_API_HASH"))
    return validate_api_credentials(credentials)


async def interactive_login(
    gateway: AccountGateway,
    phone: str | None,
    private: Path,
) -> None:
    """Run interactive terminal login with code and optional 2FA password prompts."""
    if await gateway.is_authorized():
        me = await gateway.get_me()
        emit({"authorized": True, "user_id": me.id, "username": me.username})
        return
    answer = input(f"Send a login code to {mask_phone(phone)}? [y/N] ").strip().lower()
    if answer not in ("y", "yes", "д", "да"):
        raise UserError("Cancelled: no code was requested")
    if not phone:
        raise UserError("Missing TG_PHONE in credentials.env")
    sent = await gateway.send_code(phone)
    where = "in the Telegram app" if sent.is_app else "by SMS or call"
    print(f"Telegram sent the code {where}.", file=sys.stderr)
    for _ in range(3):
        code = (
            getpass.getpass("Login code (hidden): ")
            .strip()
            .replace(" ", "")
            .replace("-", "")
        )
        try:
            await gateway.sign_in_code(phone, code=code, phone_code_hash=sent.phone_code_hash)
            break
        except CodeInvalid:
            print("Wrong code, try again.", file=sys.stderr)
        except CodeExpired as exc:
            raise UserError("The code expired; run login again") from exc
        except PasswordNeeded:
            for _ in range(3):
                try:
                    password = getpass.getpass("Two-step verification password (hidden): ")
                    await gateway.sign_in_password(password)
                    break
                except PasswordInvalid:
                    print("Wrong password, try again.", file=sys.stderr)
            else:
                raise UserError("Wrong password three times; run login again")
            break
    else:
        raise UserError("Wrong code three times; run login again")
    me = await gateway.get_me()
    emit(
        {
            "authorized": True,
            "user_id": me.id,
            "username": me.username,
            "note": f"Logged in. The session is saved in {private}",
        }
    )


class StatusService:
    """Report account authorization and credential status without creating empty sessions."""

    async def status(
        self,
        paths: ClientPaths,
        client_factory: Callable[[ClientPaths, int, str], Any],
    ) -> None:
        credentials, sources = load_credentials(paths.private_dir)
        if not credentials.get("TG_API_ID") or not credentials.get("TG_API_HASH"):
            emit({"authorized": False, "credentials_configured": False})
            return
        api_id, api_hash = validate_api_credentials(credentials)
        if not (paths.private_dir / "account.session").exists():
            emit(
                {
                    "authorized": False,
                    "credentials_configured": True,
                    "credentials_source": sorted(set(sources.values())),
                }
            )
            return
        client = client_factory(paths, api_id, api_hash)
        gateway = AccountGateway(client)
        await gateway.connect()
        try:
            authorized = await gateway.is_authorized()
            me = await gateway.get_me() if authorized else None
            emit(
                {
                    "authorized": authorized,
                    "credentials_configured": True,
                    "credentials_source": sorted(set(sources.values())),
                    "user_id": me.id if me else None,
                    "username": me.username if me else None,
                    "premium": bool(me.premium) if me else None,
                }
            )
        finally:
            await gateway.disconnect()


class LoginService:
    """Handle interactive and stepped non-interactive Telegram login."""

    def __init__(self) -> None:
        self._log = get_logger(__name__)

    async def run_interactive(
        self,
        paths: ClientPaths,
        client_factory: Callable[[ClientPaths, int, str], Any],
    ) -> None:
        if not sys.stdin.isatty():
            raise UserError(
                "login asks for codes and passwords: run it yourself in a terminal, not through an agent"
            )
        ask_credentials(paths.private_dir)
        credentials, _ = load_credentials(paths.private_dir)
        api_id, api_hash = validate_api_credentials(credentials)
        client = client_factory(paths, api_id, api_hash)
        gateway = AccountGateway(client)
        await gateway.connect()
        try:
            await interactive_login(gateway, credentials.get("TG_PHONE"), paths.private_dir)
        finally:
            await gateway.disconnect()

    async def run_step(
        self,
        command: str,
        paths: ClientPaths,
        client_factory: Callable[[ClientPaths, int, str], Any],
    ) -> None:
        credentials, _ = load_credentials(paths.private_dir)
        api_id, api_hash = validate_api_credentials(credentials)
        client = client_factory(paths, api_id, api_hash)
        gateway = AccountGateway(client)
        await gateway.connect()
        try:
            pending = paths.private_dir / "pending.json"
            if await gateway.is_authorized():
                pending.unlink(missing_ok=True)
                (paths.private_dir / "login.env").unlink(missing_ok=True)
                emit({"authorized": True})
                return
            phone = credentials.get("TG_PHONE")
            if command == "login-start":
                if not phone:
                    raise UserError("Missing TG_PHONE in credentials.env")
                sent = await gateway.send_code(phone)
                pending.write_text(json.dumps({"phone_code_hash": sent.phone_code_hash}))
                self._log.info("login step %s result=%s", "start", "code_sent")
                emit({"status": "code_sent", "delivery": sent.delivery})
                return
            step = "code" if command == "login-code" else "password"
            try:
                if command == "login-code":
                    if not pending.exists():
                        raise UserError("Run login-start first")
                    code = consume_login_secret(paths.private_dir, "TG_LOGIN_CODE")
                    phone_code_hash = json.loads(pending.read_text())["phone_code_hash"]
                    await gateway.sign_in_code(phone or "", code=code, phone_code_hash=phone_code_hash)
                else:
                    password = consume_login_secret(paths.private_dir, "TG_2FA_PASSWORD")
                    await gateway.sign_in_password(password)
            except PasswordNeeded:
                self._log.info("login step %s result=%s", step, "password_required")
                emit({"status": "password_required"})
                return
            except CodeInvalid as exc:
                raise UserError("Telegram refused the request", code="PHONE_CODE_INVALID") from exc
            except CodeExpired as exc:
                raise UserError("Telegram refused the request", code="PHONE_CODE_EXPIRED") from exc
            except PasswordInvalid as exc:
                raise UserError("Telegram refused the request", code="PASSWORD_HASH_INVALID") from exc
            pending.unlink(missing_ok=True)
            me = await gateway.get_me()
            self._log.info("login step %s result=%s", step, "authorized")
            emit({"authorized": True, "user_id": me.id, "username": me.username})
        finally:
            await gateway.disconnect()


class DialogsService:
    """List account dialogs."""

    def __init__(self, gateway: AccountGateway) -> None:
        self._gateway = gateway

    async def list(self, limit: int) -> None:
        async for d in self._gateway.iter_dialogs(limit=limit):
            emit(
                {
                    "id": d.id,
                    "title": d.name,
                    "username": messaging.username_of(d.entity),
                    "is_user": d.is_user,
                    "is_group": d.is_group,
                    "is_channel": d.is_channel,
                }
            )


class InfoService:
    """Resolve and emit metadata about a chat, user, or channel."""

    def __init__(self, gateway: AccountGateway) -> None:
        self._gateway = gateway

    async def info(self, target: str) -> None:
        peer, message, topic = await messaging.MessagesGateway(self._gateway.client).resolve(target)
        entity = await self._gateway.get_entity(peer)
        emit(
            {
                "id": self._gateway.peer_id(entity),
                "title": getattr(entity, "title", None),
                "username": messaging.username_of(entity),
                "type": type(entity).__name__,
                "message_id": message,
                "topic_id": topic,
            }
        )


class FoldersService:
    """List Telegram chat folders and resolve folder chat IDs."""

    def __init__(self, gateway: AccountGateway) -> None:
        self._gateway = gateway
        self._log = get_logger(__name__)

    async def list(self) -> Sequence[dict[str, Any]]:
        """Fetch dialog filters, emit each record and summary, and return the list."""
        records = await self._gateway.get_dialog_filters()
        for record in records:
            emit(record)
        emit({"folders": len(records)})
        self._log.info("folders listed count=%d", len(records))
        return records

    async def resolve_folder_chat_ids(self, folder_name: str) -> set[int]:
        """Resolve a folder by title (case-insensitive) or string ID into included minus excluded peer IDs."""
        needle = str(folder_name).strip()
        if not needle:
            raise UserError("Folder name must not be empty")
        needle_lower = needle.lower()
        records = await self._gateway.get_dialog_filters()

        matched: dict[str, Any] | None = None
        for record in records:
            title = str(record.get("title") or "").strip()
            if title and title.lower() == needle_lower:
                matched = record
                break
        if matched is None:
            for record in records:
                folder_id = record.get("id")
                if folder_id is not None and str(folder_id) == needle:
                    matched = record
                    break
        if matched is None:
            raise UserError(f"Chat folder not found: {folder_name}")

        include_ids = {int(peer_id) for peer_id in matched.get("include_peer_ids") or ()}
        exclude_ids = {int(peer_id) for peer_id in matched.get("exclude_peer_ids") or ()}
        resolved = include_ids - exclude_ids
        self._log.info(
            "folder resolved id=%s chats=%d",
            matched.get("id"),
            len(resolved),
        )
        return resolved

    async def assign(
        self,
        target: str,
        folder: str,
        *,
        remove_from_others: bool = True,
        execute: bool = False,
        messages_gw: Any,
    ) -> dict[str, Any]:
        """Resolve target peer and assign it to a chat folder."""
        peer, _, _ = await messages_gw.resolve(target)
        entity = await self._gateway.get_entity(peer)
        input_peer = await self._gateway.client.get_input_entity(entity)
        peer_id = self._gateway.peer_id(entity)
        result = await self._gateway.assign_peer_to_folder(
            input_peer,
            peer_id,
            folder,
            remove_from_others=remove_from_others,
            execute=execute,
        )
        emit(result)
        return result

    async def archive(
        self,
        targets: Sequence[str],
        *,
        unarchive: bool = False,
        execute: bool = False,
        messages_gw: Any,
    ) -> dict[str, Any]:
        """Resolve target peers and archive or unarchive them."""
        resolved_pairs: list[tuple[Any, int]] = []
        for t in targets:
            peer, _, _ = await messages_gw.resolve(t)
            entity = await self._gateway.get_entity(peer)
            input_peer = await self._gateway.client.get_input_entity(entity)
            resolved_pairs.append((input_peer, self._gateway.peer_id(entity)))
        result = await self._gateway.archive_peers(
            resolved_pairs,
            unarchive=unarchive,
            execute=execute,
        )
        emit(result)
        return result


class TopicsService:
    """List forum topics in a supergroup/forum chat."""

    def __init__(self, gateway: AccountGateway, messages: Any) -> None:
        self._gateway = gateway
        self._messages = messages
        self._log = get_logger(__name__)

    async def list(
        self,
        target: str,
        *,
        query: str | None = None,
        limit: int = 50,
    ) -> None:
        """Resolve a forum peer, fetch its topics, and emit each topic plus summary."""
        validated_limit = validate_topics_limit(limit)
        normalized_query = normalize_topic_query(query)
        peer, _, _ = await self._messages.resolve(target)
        result = await self._gateway.get_forum_topics(
            peer,
            query=normalized_query,
            limit=validated_limit,
        )
        topics = list(result.get("topics") or ())
        for topic in topics:
            emit(topic)
        count = int(result.get("count", len(topics)))
        emit({"count": count, "returned": len(topics)})
        self._log.info("topics listed count=%d returned=%d", count, len(topics))


class ChatManagementService:
    """Create broadcast channels and supergroups on the owner's Telegram account."""

    def __init__(self, gateway: AccountGateway) -> None:
        self._gateway = gateway
        self._log = get_logger(__name__)

    async def create(
        self,
        title: str,
        kind: str = "channel",
        *,
        about: str | None = None,
        username: str | None = None,
        forum: bool = False,
        execute: bool = False,
    ) -> dict[str, Any]:
        """Validate inputs and create a Telegram channel or supergroup (dry-run by default)."""
        clean_title = validate_chat_title(title)
        clean_kind = validate_chat_kind(kind)
        clean_about = normalize_chat_about(about)
        clean_username = normalize_chat_username(username)
        if forum and clean_kind != "group":
            raise UserError("forum=true is only valid when kind='group'")
        result = await self._gateway.create_chat(
            clean_title,
            clean_kind,
            about=clean_about,
            username=clean_username,
            forum=bool(forum),
            execute=bool(execute),
        )
        emit(result)
        return result

    async def edit(
        self,
        target: str,
        *,
        title: str | None = None,
        about: str | None = None,
        photo: str | None = None,
        export_invite: bool = False,
        outbox_dir: Any = None,
        execute: bool = False,
        messages_gw: Any = None,
    ) -> dict[str, Any]:
        """Validate inputs and edit title, description, photo, or export invite link of a channel/group."""
        from telegram_user_mcp.infrastructure.outbox import outbox_file

        if title is None and about is None and photo is None and not export_invite:
            raise UserError("Specify at least one of: title, about, photo, or export_invite")
        clean_title = validate_chat_title(title) if title is not None else None
        clean_about = normalize_chat_about(about) if about is not None else None
        resolved_photo: str | None = None
        if photo is not None:
            if outbox_dir is None:
                raise UserError("Outbox directory is not configured for photo upload")
            resolved_photo = str(outbox_file(outbox_dir, photo))
        if messages_gw is not None:
            peer, _, _ = await messages_gw.resolve(target)
        else:
            peer = target
        result = await self._gateway.edit_chat(
            peer,
            title=clean_title,
            about=clean_about,
            photo_path=resolved_photo,
            export_invite=bool(export_invite),
            execute=bool(execute),
        )
        emit(result)
        return result
