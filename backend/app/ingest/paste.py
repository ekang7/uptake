from datetime import date, datetime, time, UTC

from app.models import Role, Source, SourceMessage
from app.ingest.common import unique


def parse_pasted(text: str, supplied_date: date | None = None) -> list[SourceMessage]:
    if not text.strip():
        raise ValueError("pasted text must not be blank")
    timestamp = datetime.combine(supplied_date, time.min, UTC) if supplied_date else None
    return unique([SourceMessage(id="pasted-1", source=Source.PASTED, chat_id="pasted",
                                 chat_title="Pasted text", role=Role.USER, timestamp=timestamp, text=text)])
