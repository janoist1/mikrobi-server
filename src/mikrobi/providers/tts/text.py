"""Hungarian segmentation and SSML. No I/O. Ported in part, see the package notice."""

from dataclasses import dataclass

# A character is at most four UTF-8 bytes, so this also keeps a segment in 2,048 bytes.
MAX_CHARS = 500
FIRST_MIN = 14  # The first segment may end at a comma after this many characters,
FIRST_FORCE = 48  # and at a safe word from here on, so that speech starts early.
LATER_MIN = 50
LIST_MAX = 200  # A list of numbers may end a segment at a comma from here on.
QUOTE_MAX = 200  # An unclosed quote or bracket cannot hold back sentences for longer.

TERMINATORS = ("!", "?", "…", "..")
OPENERS = "„“”\"'»«(["
CLOSERS = "“”\"'’»«)]*_`"
# Never end a segment on these words, and expect an ordinal after them.
FUNCTION_WORDS = frozenset(
    "a az egy és s meg hogy de mert vagy ha is nem már még csak the ez az e".split()
)
MONTHS = frozenset(
    "január február március április május június július augusztus szeptember október "
    "november december jan febr feb márc már ápr máj jún júl aug szept okt nov dec".split()
)
# A dot after these belongs to the word, whatever follows.
ABBREVIATIONS = frozenset(
    "dr ifj id özv prof mr mrs ms sz szt st kb ún pl ill vö ld tel u br gr kr bp krt ker "
    "hiv ua uő évf ezr alez szds őrm kft bt zrt nyrt kkt".split()
)
BEFORE_NUMBER = MONTHS | {"max", "min", "old", "bek", "em", "fsz"}


@dataclass(frozen=True, slots=True, repr=False)
class Segment:
    """Clean text for synthesis, captions and history. Emoji is the unspoken mood cue."""

    index: int
    text: str
    sentence_end: bool
    emoji: str | None = None


def _bare(word: str) -> str:
    return word.strip(OPENERS + CLOSERS + ".,;:!?…").casefold()


def _dot_ends(stem: str, before: str, after: str) -> bool:
    """Decide on `stem.` followed by a space and a character that is not lowercase."""
    if stem[-1:].isdigit():
        # Years, dates and ordinals: '2026. 12. 5.', '1. Lépés', 'Az 1. Magyar', 'és 2. Béla'.
        year = len(stem) == 4 and stem.isdigit()
        ordinal = not before or before.endswith(".") or _bare(before) in FUNCTION_WORDS
        return after.isupper() and not year and not ordinal
    last = stem.rpartition(".")[2]
    if last and not last.strip("IVXLC"):
        return False  # 'XIV. Lajos'
    last = last.casefold()
    if len(last) == 1 and last.isalpha():
        # Initials and 'u. 5.', but 'ő' and 'ó' are words.
        return last in "őó" and not after.isdigit()
    return last not in ABBREVIATIONS and not (after.isdigit() and last in BEFORE_NUMBER)


def ends_sentence(text: str, after: str) -> bool:
    """Whether `text`, including its trailing space, ends before the word starting with `after`."""
    if after.islower():
        return False
    head = text.rstrip().rstrip(CLOSERS).rstrip()
    if head.endswith(TERMINATORS):
        return True
    newline = "\n" in text[len(text.rstrip()) :]
    if head.endswith("."):
        *before, word = head.split()
        if _dot_ends(word[:-1].lstrip(OPENERS), before[-1] if before else "", after):
            return True
        return newline and bool(before) and not after.isdigit()  # Keep '1.' with its item.
    return newline and not (head[-1:].isdigit() and after.isdigit())


def _dash(text: str) -> int | None:
    """Where a lone dash with no word after it yet starts: 'Gyere! – mondta', '- alma', '-5'."""
    at = len(text.rstrip()) - 1
    lone = at >= 0 and text[at] in "-–—" and (at == 0 or text[at - 1].isspace())
    return at if lone else None


def _gap(text: str) -> int:
    """The last place between two words, if possible not between two groups of digits.

    Only a single word that fills the whole text is cut inside.
    """
    gaps = [at for at in range(1, len(text)) if text[at - 1].isspace() and not text[at].isspace()]
    words = [at for at in gaps if not (text[:at].rstrip()[-1].isdigit() and text[at].isdigit())]
    return (words or gaps or [len(text)])[-1]


def _pauses(text: str, after: str, minimum: int) -> bool:
    head = text.rstrip().rstrip(CLOSERS)
    if len(head) <= minimum or head[-1] not in ",;:":
        return False
    # '3, 5 és 7' stays whole, but numbers take long to say, so a long list does not.
    return len(head) >= LIST_MAX or not (head[-2].isdigit() and after.isdigit())


def _splittable(text: str, after: str) -> bool:
    """A word that can end a segment without punctuation. Numbers, dates and names stay whole."""
    word = text.split()[-1].strip(OPENERS + CLOSERS)
    return (
        word[-1:].isalpha()
        and _bare(word) not in FUNCTION_WORDS | MONTHS
        and not (word[0].isupper() and after.isupper())
    )


class Segmenter:
    """One reply. Any split of the same text gives the same segments, and no word is lost.

    Every decision falls when the next word starts, so it sees the whole
    previous word and never waits for more than one character after it. A lone
    dash is not a word, so there the next one decides.

    The first segment may end at a pause after first_min characters and must
    end at the last safe word once first_force have arrived.
    """

    def __init__(self, *, first_min: int = FIRST_MIN, first_force: int = FIRST_FORCE) -> None:
        if not 0 < first_min < first_force <= MAX_CHARS:
            raise ValueError("invalid first segment limits")
        self._first_min = first_min
        self._first_force = first_force
        self._text = ""
        self._safe = 0
        self._count = 0
        self._emoji: str | None = None
        self._quote = self._angle = self._done = False
        self._brackets = 0

    def feed(self, text: str) -> list[Segment]:
        if self._done:
            raise RuntimeError("reply already finished")
        found: list[Segment] = []
        for char in text:
            if self._text or not char.isspace():
                self._push(char, found)
        return found

    def finish(self) -> list[Segment]:
        """Release the rest. The missing next word counts as a new sentence."""
        found: list[Segment] = []
        if (dash := _dash(self._text)) and not self._done:
            self._boundary("-", dash, found)
        if self._text and not self._done:
            head = self._text.rstrip().rstrip(CLOSERS)
            self._cut(len(self._text), head.endswith((".", *TERMINATORS)), found)
        self._done = True
        return found

    def _push(self, char: str, found: list[Segment]) -> None:
        if not char.isspace():
            self._start(char, found)
        self._text += char
        self._track(char)
        if self._safe and not self._count and len(self._text) >= self._first_force:
            self._cut(self._safe, False, found)
        if len(self._text) >= MAX_CHARS:
            self._cut(self._safe or _gap(self._text), False, found)

    def _start(self, char: str, found: list[Segment]) -> None:
        """Find the word that starts here, with the dash before it if there is one."""
        spaced = self._text[-1:].isspace()
        dash = _dash(self._text)
        if dash is None:
            if spaced and char not in "-–—":
                self._boundary(char, len(self._text), found)
        elif dash:
            # A bullet on its own line, or a sign as in '-5', counts as the word itself.
            line = "\n" in self._text[len(self._text[:dash].rstrip()) : dash]
            self._boundary(char if spaced and not line else "-", dash, found)

    def _boundary(self, after: str, at: int, found: list[Segment]) -> None:
        text = self._text[:at]
        if self._quote or self._angle or self._brackets:
            if len(text) < QUOTE_MAX:
                return
            self._quote = self._angle = False
            self._brackets = 0
        if ends_sentence(text, after):
            self._cut(len(text), True, found)
        elif _pauses(text, after, LATER_MIN if self._count else self._first_min):
            self._cut(len(text), False, found)
        elif len(text.rstrip()) >= self._first_min and _splittable(text, after):
            self._safe = len(text)

    def _track(self, char: str) -> None:
        """Hungarian „…” and the mixtures models produce, tracked across cuts."""
        before = self._text[-2:-1]
        if (char == "(" and before in (":", ";")) or (
            char == '"' and before.isdigit() and not self._quote
        ):
            return  # A sad smiley or an inch mark
        if char in '“"':
            self._quote = not self._quote
        elif char in "„”":
            self._quote = char == "„"
        elif char in "»«":
            self._angle = not self._angle
        elif char in "([":
            self._brackets += 1
        elif char in ")]":
            self._brackets = max(0, self._brackets - 1)

    def _cut(self, at: int, sentence_end: bool, found: list[Segment]) -> None:
        raw, self._text = self._text[:at], self._text[at:]
        self._safe = 0
        text, emoji = clean(raw)
        self._emoji = self._emoji or emoji
        if any(char.isalnum() for char in text):
            found.append(Segment(self._count, text, sentence_end, self._emoji))
            self._count += 1
            self._emoji = None  # A lone emoji waits for the next spoken segment.


def _pictograph(char: str) -> bool:
    code = ord(char)
    return (
        0x2300 <= code < 0x2400
        or 0x2600 <= code < 0x27C0
        or 0x2B00 <= code < 0x2C00
        or 0x1F000 <= code < 0x1FB00
    )


def _spoken(char: str) -> bool:
    """XML 1.0 characters without emoji joiners, selectors, keycaps and flag tags."""
    code = ord(char)
    return (
        char.isprintable()
        and not _pictograph(char)
        and code not in (0xFE0E, 0xFE0F, 0x20E3, 0xFFFE, 0xFFFF)
    )


def clean(raw: str) -> tuple[str, str | None]:
    """Drop emoji, control characters and Markdown marks. Return the first emoji too."""
    emoji = next((char for char in raw if _pictograph(char)), None)
    joined = "".join(
        char if _spoken(char) else " " if char.isspace() or char < " " else "" for char in raw
    )
    for mark in ("**", "__", "~~", "`"):
        joined = joined.replace(mark, "")
    padded = f" {joined} "
    text = "".join(
        char
        for left, char, right in zip(padded, padded[1:], padded[2:], strict=False)
        if char not in "*_"
        or (left.isspace() and right.isspace())
        or (left.isdigit() and right.isdigit())
    )
    words = text.split()
    if words and not words[0].strip("#>-–•*"):
        del words[0]  # Heading or bullet. '-5 fok' keeps its sign.
    return " ".join(words), emoji


def pronounce(text: str, words: tuple[tuple[str, str], ...]) -> str:
    """Replace the longest entry at each word start, once. Hungarian suffixes stay."""
    entries = sorted(words, key=lambda entry: -len(entry[0]))
    result: list[str] = []
    at = 0
    while at < len(text):
        starts = at == 0 or not text[at - 1].isalnum()
        written, spoken = next(
            (entry for entry in entries if starts and text.startswith(entry[0], at)),
            (text[at], text[at]),
        )
        result.append(spoken)
        at += len(written)
    return "".join(result)


@dataclass(frozen=True, slots=True)
class Style:
    """Per-segment change: rate in percent, and the pause after a sentence, for stories."""

    rate: int = 0
    pause_ms: int = 0

    def __post_init__(self) -> None:
        if not -50 <= self.rate <= 50 or not 0 <= self.pause_ms <= 3000:
            raise ValueError("invalid speech style")


@dataclass(frozen=True, slots=True, repr=False)
class Voice:
    """Injected voice, its base prosody in percent and its pronunciation entries."""

    name: str
    rate: int = 0
    pitch: int = 0
    words: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        plain = "".join(char for char in self.name if char not in "-:._")
        if (
            not (plain.isascii() and plain.isalnum())
            or len(self.name) > 128
            or self.name.count("-") < 2
            or not -50 <= self.rate <= 50
            or not -50 <= self.pitch <= 50
            or len(self.words) > 64
            or any(not key or len(key) > 64 or len(to) > 128 for key, to in self.words)
        ):
            raise ValueError("invalid voice")


def ssml(segment: Segment, voice: Voice, style: Style) -> str:
    """Wrap one segment. Only its text and pronunciations are free, and both are escaped."""
    body = pronounce(segment.text, voice.words)
    body = "".join(char for char in body if _spoken(char) or char == " ")
    body = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    rate = max(-50, min(50, voice.rate + style.rate))
    if rate or voice.pitch:
        body = f"<prosody rate='{rate:+d}%' pitch='{voice.pitch:+d}%'>{body}</prosody>"
    if segment.sentence_end and style.pause_ms:
        body += f"<break time='{style.pause_ms}ms'/>"
    if not voice.name.lower().startswith("hu-hu-"):  # A multilingual voice.
        body = f"<lang xml:lang='hu-HU'>{body}</lang>"
    return (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='hu-HU'>"
        f"<voice name='{voice.name}'>{body}</voice></speak>"
    )
