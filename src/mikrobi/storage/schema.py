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
)
