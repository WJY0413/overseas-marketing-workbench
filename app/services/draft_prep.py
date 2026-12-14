"""Workbook CC exclusions belong to the current draft preparation only."""
from collections.abc import Collection
from dataclasses import dataclass, field
from hashlib import sha256
import json
from secrets import token_hex

from sqlalchemy import delete
from sqlmodel import Session

from app.models import AppSetting, DraftPrepItem
from app.services.app_settings import get_app_setting, set_app_setting

_KEY = "draft_prep_cc_exclusions"


@dataclass
class PrepCC:
    contact_ids: set[int] = field(default_factory=set)
    hashes: set[str] = field(default_factory=set)
    salt: str = ""

    def digest(self, email: str) -> str:
        return sha256((self.salt + email.strip().casefold()).encode()).hexdigest()

    def exclude(self, emails: set[str]) -> None:
        self.salt = token_hex(16)
        self.hashes = {self.digest(email) for email in emails}

    @classmethod
    def load(cls, session: Session) -> "PrepCC":
        value = get_app_setting(session, _KEY)
        if not value:
            return cls()
        data = json.loads(value)
        return cls(set(data["ids"]), set(data["hashes"]), data["salt"])

    def save(self, session: Session) -> None:
        if not self.contact_ids:
            session.exec(delete(AppSetting).where(AppSetting.key == _KEY))
            return
        data = {"ids": list(self.contact_ids), "hashes": list(self.hashes), "salt": self.salt}
        set_app_setting(session, _KEY, json.dumps(data), commit=False)


def discard_prep(session: Session, contact_ids: Collection[int] | None = None) -> int:
    items = delete(DraftPrepItem)
    if contact_ids is not None:
        items = items.where(DraftPrepItem.contact_id.in_(contact_ids))
    count = session.exec(items).rowcount or 0
    if contact_ids is None:
        session.exec(delete(AppSetting).where(AppSetting.key == _KEY))
    elif count:
        scope = PrepCC.load(session)
        if scope.contact_ids.intersection(contact_ids):
            scope.contact_ids.difference_update(contact_ids)
            scope.save(session)
    return count
