"""Provider completion contract for a single upload and answer (TRN-3/4, FEN-1/6)."""

type Ticket = tuple[str, int]


class Turn:
    """Pre: admitted sid, positive turn, upload closed. One owner per turn.

    Post: each matching completion advances asr -> model -> tts -> ready.
    A fence retires the ticket synchronously, including on loss (SES-3).
    Inv: only the current stage and ticket can authorize a completion. After
    retirement no callback can publish text, audio or effects or revive work.
    """

    def __init__(self, ticket: Ticket):
        self.ticket = ticket
        self.stage = "asr"

    def complete(self, ticket: Ticket, stage: str) -> bool:
        following = {"asr": "model", "model": "tts", "tts": "ready"}
        if ticket != self.ticket or stage != self.stage or stage not in following:
            return False
        self.stage = following[stage]
        return True

    def fence(self) -> None:
        self.stage = "retired"
