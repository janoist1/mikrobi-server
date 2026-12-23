"""SV-025 storage interface 1. One SQLite file that one thread of this process reads and writes.

    async with opened(folder, failed) as store:
        await store.run(place, work)         # one transaction, with its result
        store.post(place, work)              # the same without waiting, in call order

    operation = await begin(store, place, id, request)
    if operation.fresh:                      # only now may the effect start
        ...
        await settle(store, place, id, Outcome.DONE)

Preconditions
    `folder` exists, belongs to this user and has mode 0700, on a local POSIX filesystem.
    `work` is synchronous and touches the database only through the Rows that it gets.
Invariants
    Nothing here waits for the disk on the event loop.
    Rows is the only way to a table, and it always belongs to one Place. So no query can
    leave out the household or the device. The id of a turn or operation is unique per place.
    A second process cannot open the same folder.
    A migration in schema.py never changes once it is on `main`. A file of a newer schema is refused.
Postconditions
    A transaction is on the disk when run() returns. A crash before its commit leaves nothing of it.
    A failure rolls back and raises StorageError, or is given to `failed` for post(). Both have
    only a fixed word, because the text of an SQLite error could quote.
    A cancelled run() may still commit, or never start. begin() then answers what is true.
    Deleted rows are overwritten in the file. At the end every posted write is done first.
Operations
    `fresh` is true for one caller. From that commit until settle() the outcome is UNCERTAIN, also
    after a restart: the effect may have happened. Read it back, then settle. Never repeat it.
    A settled outcome is final. A new attempt needs a new id.
"""
