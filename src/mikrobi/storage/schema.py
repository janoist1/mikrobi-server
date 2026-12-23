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
)
