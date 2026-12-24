"""Every version of the database. Entry n brings a file from version n to n + 1."""

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """
        CREATE TABLE operations (
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            id TEXT NOT NULL,
            request TEXT NOT NULL,
            outcome TEXT NOT NULL,
            result TEXT NOT NULL,
            PRIMARY KEY (household, device, id)
        ) STRICT
        """,
    ),
    (  # SV-027. `n` is the order of the turns. A day of `days` is one compressed JSON list.
        """
        CREATE TABLE turns (
            n INTEGER PRIMARY KEY,
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            id TEXT NOT NULL,
            day TEXT NOT NULL,
            at_ms INTEGER NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            UNIQUE (household, device, id)
        ) STRICT
        """,
        "CREATE INDEX turns_by_day ON turns (household, device, day)",
        """
        CREATE TABLE days (
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            day TEXT NOT NULL,
            turns BLOB NOT NULL,
            PRIMARY KEY (household, device, day)
        ) STRICT
        """,
    ),
    (  # SV-071. The device is always "*", because the household was asked. `n` is the order.
        """
        CREATE TABLE asked (
            n INTEGER PRIMARY KEY,
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            kind TEXT NOT NULL,
            solution TEXT NOT NULL,
            UNIQUE (household, device, kind, solution)
        ) STRICT
        """,
    ),
    (  # SV-060. Facts have a place without a device. `rank` 0 is the most important note of a day.
        """
        CREATE TABLE facts (
            n INTEGER PRIMARY KEY AUTOINCREMENT,
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            day TEXT NOT NULL,
            text TEXT NOT NULL
        ) STRICT
        """,
        """
        CREATE TABLE notes (
            n INTEGER PRIMARY KEY AUTOINCREMENT,
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            day TEXT NOT NULL,
            rank INTEGER NOT NULL,
            text TEXT NOT NULL
        ) STRICT
        """,
        "CREATE INDEX notes_by_day ON notes (household, device, day)",
        """
        CREATE TABLE digests (
            household TEXT NOT NULL,
            device TEXT NOT NULL,
            day TEXT NOT NULL,
            attempts INTEGER NOT NULL,
            done INTEGER NOT NULL,
            PRIMARY KEY (household, device, day)
        ) STRICT
        """,
    ),
    # SV-034. So many characters at the end of the answer tell of a device. In a list of `days`
    # it is the last entry, which older ones do not have.
    ("ALTER TABLE turns ADD COLUMN beside INTEGER NOT NULL DEFAULT 0",),
)
