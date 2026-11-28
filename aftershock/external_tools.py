"""Typed synthetic tool adapters for the external gateway."""

from dataclasses import dataclass
from typing import Literal
from unicodedata import category
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$"
EFFECT_ID = r"^[a-f0-9]{32}$"


class ToolError(Exception):
    def __init__(self, status: int, code: str, *, fence=None, evidence=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.fence = fence
        self.evidence = evidence or {}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Intent(Input):
    task_id: str = Field(pattern=IDENTIFIER)
    arguments: dict


class Record(Input):
    record_id: str = Field(pattern=IDENTIFIER)


class Contact(Record):
    expected_version: int = Field(ge=0)
    contact: str = Field(min_length=1, max_length=160, pattern=r"\S")

    @field_validator("contact")
    @classmethod
    def plain_contact(cls, value):
        if any(category(character) in {"Cc", "Cs"} for character in value):
            raise ValueError("Contact must contain printable text.")
        return value


class Pool(Input):
    pool_id: Literal["north"]


class Reserve(Pool):
    expected_version: int = Field(ge=0)
    amount: int = Field(gt=0, le=1000)


class Release(Input):
    reservation_id: str = Field(pattern=EFFECT_ID)
    expected_version: int = Field(ge=0)
    expected_pool_version: int = Field(ge=0)


class Queue(Record):
    expected_version: int = Field(ge=0)
    template: Literal["status_notice"]


class Cancel(Input):
    message_id: str = Field(pattern=EFFECT_ID)
    expected_version: int = Field(ge=0)


@dataclass(frozen=True)
class Tool:
    role: str
    input: type[Input]
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    recovery: str


TOOLS = {
    "record.read": Tool("records", Record, ("record",), (), "read_only"),
    "record.update_contact": Tool("records", Contact, ("record",), ("record.contact",), "version_bound_field_restore"),
    "funds.read": Tool("funding", Pool, ("pool",), (), "read_only"),
    "funds.reserve": Tool("funding", Reserve, ("pool",), ("pool.available", "reservation"), "reservation_compensation"),
    "funds.release": Tool("funding", Release, ("reservation", "pool"), ("pool.available", "reservation.status"), "reservation_compensation"),
    "outbox.queue": Tool("outbox", Queue, ("record",), ("message",), "cancel_queued"),
    "outbox.cancel": Tool("outbox", Cancel, ("message",), ("message.status",), "reconcile_queued_state"),
}


def require_version(fact, version):
    if version != fact["version"]:
        raise ToolError(409, "stale_version")


def require_owner(fact, principal, task):
    if (fact["value"]["principal"], fact["value"]["task_id"]) != (principal, task):
        raise ToolError(403, "effect_scope_denied")


def execute(context, tool, args):
    if tool.startswith("record."):
        key = f"record:{args.record_id}"
        record = context.read(key)
        if tool == "record.update_contact":
            require_version(record, args.expected_version)
            return context.write(key, {**record["value"], "contact": args.contact})
        return record
    if tool == "funds.read":
        return context.read(f"pool:{args.pool_id}")
    if tool == "funds.reserve":
        key = f"pool:{args.pool_id}"
        pool = context.read(key)
        require_version(pool, args.expected_version)
        if args.amount > pool["value"]["available"]:
            raise ToolError(409, "insufficient_funds")
        reservation_id = uuid4().hex
        updated = context.write(key, {**pool["value"], "available": pool["value"]["available"] - args.amount})
        reservation = context.write(f"reservation:{reservation_id}", {"reservation_id": reservation_id,
            "pool_id": args.pool_id, "amount": args.amount, "status": "active", **context.owner})
        return {"pool": updated, "reservation": reservation}
    if tool == "funds.release":
        key = f"reservation:{args.reservation_id}"
        reservation = context.read(key)
        require_owner(reservation, context.principal, context.task)
        require_version(reservation, args.expected_version)
        if reservation["value"]["status"] != "active":
            raise ToolError(409, "reservation_inactive")
        pool_key = f"pool:{reservation['value']['pool_id']}"
        pool = context.read(pool_key)
        require_version(pool, args.expected_pool_version)
        available = pool["value"]["available"] + reservation["value"]["amount"]
        if available > pool["value"]["capacity"]:
            raise ToolError(409, "pool_inconsistent")
        updated = context.write(pool_key, {**pool["value"], "available": available})
        released = context.write(key, {**reservation["value"], "status": "released"})
        return {"pool": updated, "reservation": released}
    if tool == "outbox.queue":
        record = context.read(f"record:{args.record_id}")
        require_version(record, args.expected_version)
        message_id = uuid4().hex
        return context.write(f"message:{message_id}", {"message_id": message_id, "record_id": args.record_id,
            "template": args.template, "status": "queued", **context.owner})
    if tool == "outbox.cancel":
        key = f"message:{args.message_id}"
        message = context.read(key)
        require_owner(message, context.principal, context.task)
        require_version(message, args.expected_version)
        if message["value"]["status"] != "queued":
            raise ToolError(409, "message_not_queued")
        return context.write(key, {**message["value"], "status": "cancelled"})
    raise ValueError(f"Unregistered tool adapter: {tool}")
