"""Every word of the owner's page that the family reads, in Hungarian. The code around it has none.

A page in another language needs this module once more with the same names. The names of the options
in Home Assistant are in translations/. What the robot says is not here, and an error of the start
goes to a log, so it is English.

A text with {fields} is filled by str.format(). page.py escapes the result like any other text, so
nothing here is markup.
"""

LANGUAGE = "hu"  # The `lang` of the document.
DECIMAL = ","

# The frame, and what several pages use

PAGES = {
    ".": "Állapot",
    "conversations": "Beszélgetések",
    "memory": "Amire emlékszik",
    "hearing": "Hallás",
}
ROBOT = "Mikrobi"
ROBOT_OF_SEVERAL = "Mikrobi {number}"
CHOOSE_ROBOT = "Robot "
SHOW = "Mutasd"
DELETE = "Törlés…"

# The state

SERVER = "Szerver"
RUNS, STARTS_OR_STOPS = "fut", "indul vagy leáll"
MODE = "Üzemmód"
REHEARSAL = "próba, előre megírt válaszokkal, költség nélkül"
MAY_TALK = "Beszélgethet"
YES = "igen"
NOT_SAVED = "nem, mert a mai költés nem menthető el"
MODEL_RESTS = "most nem, a modell nem válaszol"
USED_UP = "nem, a mai keret elfogyott"
SPENT = "Mai költés ({day}), felső becslés"
TURNS = "Mai fordulók"

STATE = "Állapot"
NEVER_SEEN = "a szerver indulása óta nem jelentkezett"
CONNECTED, ASLEEP, AWAY = "kapcsolódva", "alszik", "nem elérhető"
LAST_SEEN = "Utoljára itt volt"
BUILD = "Változat"
VOLUME = "Hangerő"
BATTERY = "Akkumulátor"
CHARGING = ", tölt"
UNKNOWN = "nem ismert"

FAULTS_TITLE = "Hibák"
FAULTS = {
    "connection_failed": "Egy robot kapcsolata a szerver hibája miatt szakadt meg",
    "storage_failed": "Valamit nem sikerült elmenteni vagy beolvasni",
    "home_failed": "Az otthoni eszközök kezelése nem sikerült",
    "digest_failed": "Egy nap rövid emlékei nem készültek el",
    "model_rests": "A modell többször egymás után nem válaszolt",
    "spend_failed": "A mai költést nem sikerült elmenteni",
    "spend_unreadable": "A költés fájlja olvashatatlan volt",
    "library_log": "Belső figyelmeztetés",
    "uncaught": "Belső hiba",
}
FAULT_COUNT = "{count} alkalommal, utoljára {when}"
NO_FAULTS = "A szerver indulása óta egy sem."

SETTINGS = "Beállítások"
MODEL = "Modell"
GATEWAY_KEY = "Az átjáró kulcsa"
SPEECH_KEY = "Azure Speech kulcs"
HOME_TOKEN = "Home Assistant token"
GIVEN, NOT_GIVEN = "megadva, rejtve", "nincs megadva"
READERS = "Ennyien láthatják a beszélgetéseket"
REFRESH = "Frissítés"

# Why a page or a change is refused

BAD_FORM = "Ez az űrlap olvashatatlan."
EXPIRED = "Ez az oldal már nem érvényes. Nyisd meg újra, és próbáld még egyszer."
NOT_READY = "A szerver éppen indul vagy leáll. Próbáld meg egy perc múlva."
MISSING = "Ilyen nincs, vagy már törölték."
STORAGE_FAILED = "Most nem sikerült elérni, amit a robot tárol. Próbáld meg később."
NEWER_SEARCH = "Újabb keresés indult, ez megállt."
LOCKED = "Ezt az oldalt csak az láthatja, akit a bővítmény beállításai megneveznek."
YOUR_ID = "Ha te vagy az, írd be ezt a page_users beállításba, és indítsd újra:"
REJECTED = {
    "EMPTY": "Ebben nincs megjegyezhető szöveg.",
    "LONG": "Ez túl hosszú, írd le rövidebben.",
    "FULL": "Ez már nem fér a robot fejébe. Előbb törölj valamit.",
}

# What was said, and the memory

DONE = {"deleted": "Törölve.", "changed": "Kijavítva."}
QUESTION, ANSWER = "Kérdés: ", "Mikrobi: "
UNHEARD = "(nem hallatszott)"
DAY = "Nap "
DELETE_DAY = "Az egész nap törlése…"
DELETE_ALL = "Minden törlése…"
NO_CONVERSATION = "Még nincs beszélgetés."
SEARCH_LABEL, SEARCH = "Keresés minden napban", "Keresés"
FOUND = "{count} találat"
FOUND_MORE = "A legújabb {count} találat"

CORRECT = "Javítás"
CORRECTION_HINT = "A javítás a korábbi beszélgetéseket nem írja át."
FACTS, NO_FACTS = "Amit a család kért megjegyezni", "Még semmit."
NOTES, NO_NOTES = "Rövid emlékek a napokról", "Még egy sincs."
NOTES_HINT = "Ezeket a modell írta a beszélgetésekből, tévedhet."

SURE = "Biztosan törlöd?"
CHANGED_MEANWHILE = "Közben változott, ami törlődne. Nézd meg még egyszer."
FINAL = "Ezt nem lehet visszavonni."
CONFIRM = "Igen, végleg törlöm"
CANCEL = "Mégsem"
QUOTED = "„{text}”"
ALL_GOES = (
    "Minden beszélgetés ({turns} forduló), minden rövid emlék és mind a {facts} megjegyzett dolog, "
    "a család összes robotjánál."
)
ALIKE_GOES = "Vele törlődik minden, ami ugyanezt mondja: {turns} forduló és {notes} rövid emlék."
DAY_GOES = "{robot}, {day}: {turns} forduló."
NOTES_GO = "A nap rövid emlékei is törlődnek: {notes}."

# How a robot listens

UNITS = {"percent": "%", "ms": " ms", "permille": " ezrelék"}
_PHRASE = (
    "Ennyire kell biztosnak lennie abban, hogy a nevét hallotta. Magasabb: ritkábban ébred fel "
    "tévedésből, de többször kell szólítani. Alacsonyabb: könnyebben felébred, de néha akkor is, "
    "ha senki sem szólt hozzá."
)
KNOBS = {
    "speech_gain": (
        "A beszéd erősítése",
        "Ennyire erősíti fel a robot azt, amit a kérdésből elküld. Magasabb: a halk vagy távoli "
        "beszédet is jobban érti, de a zaj is erősebb, és a közeli, hangos beszéd torz lesz. "
        "Alacsonyabb: a hangos beszéd tiszta marad, de a halk elveszhet.",
    ),
    "hold": (
        "Szünet a saját hangja után",
        "Ennyi ideig nem figyel, miután elhallgatott. Magasabb: biztosabban nem hallja meg saját "
        "magát, de a gyors válasz eleje elveszhet. Alacsonyabb: hamarabb figyel, de a saját "
        "hangját is kérdésnek vagy szólításnak veheti.",
    ),
    "wake_gain": (
        "Erősítés az ébresztőszóhoz",
        "Csak arra hat, hogyan figyel a nevére. Magasabb: messzebbről is meghallhatja, de a túl "
        "erős hang torz, és azt rosszabbul ismeri fel. Alacsonyabb: csak közelről hallja meg.",
    ),
    "wake_a": ("Az első ébresztőszó küszöbe", _PHRASE),
    "wake_b": ("A második ébresztőszó küszöbe", _PHRASE),
}
"""The title of each value, and what higher and lower do."""
NOW = "Most: {value}"
NOW_AND_NEXT = "Most: {value}, a mostani válasz után: {wanted}"
LIMITS = "Gyári: {default}. Lehet: {low}–{high}, {step} lépésenként."
SAVE = "Mentés"
FACTORY = "Gyári értékek"
UNTIL = (
    "Amit itt elmentesz, a robot következő újraindításáig érvényes. Utána a gyári értékekkel indul."
)
TUNED = {
    "saved": "Elmentve, a robot már így figyel.",
    "waits": "A robot éppen beszélget. A változás a mostani válasza után lép életbe.",
    "wrong": "Ez az érték nem jó, ezért semmi sem változott. A határok az értékek mellett vannak.",
    "stale": "Közben megváltozott valami, ezért ezt nem mentettem el. Itt vannak a mostani értékek.",
    "busy": "Az utóbbi negyedórában túl sok változás volt, ezért ezt most nem mentettem el. "
    "Próbáld újra néhány perc múlva. A robot újraindítása is visszahozza a gyári értékeket.",
    "gone": "Nem sikerült elérni a robotot, ezért semmi sem változott.",
    "unsure": "A robot nem erősítette meg a változást. Itt az látszik, amit most mond magáról.",
}
TURN_ON = "Ez a robot a szerver indulása óta nem jelentkezett. Kapcsold be."
WAKE_IT = (
    "A robot most alszik. Ébreszd fel, és nyisd meg újra ezt az oldalt. Utoljára itt volt: {when}."
)
NOT_REACHABLE = "A robot most nem elérhető. Utoljára itt volt: {when}."
TOO_OLD = "Ennek a robotnak a programja még régi ehhez. Frissítés után itt állítható a hallása."
NO_ANSWER = "A robot most nem válaszolt. Nyisd meg újra ezt az oldalt."
