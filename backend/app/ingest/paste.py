from datetime import date, datetime, time, UTC
from uuid import uuid4

from app.ingest.common import message
from app.models import Role, Source, SourceMessage


def parse_pasted(text: str, supplied_date: date | None = None, *,
                 paste_id: str | None = None) -> list[SourceMessage]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("pasted text must not be blank")
    if supplied_date is not None and not isinstance(supplied_date, date):
        raise ValueError("invalid pasted date")
    timestamp = datetime.combine(supplied_date, time.min, UTC) if supplied_date else None
    ident = f"pasted-{uuid4()}" if paste_id is None else paste_id
    return [message(ident=ident, source=Source.PASTED, chat_id=ident,
                    title="Pasted text", role=Role.USER, when=timestamp, text=text)]
