"""SV-027 history interface 1. What was said at one place, by the day, also after a restart.

    memory = await remembered(store, place, zone, utc_ms, kept)    # one per place and store

    memory.begin(id, question)            # a new turn. The id is unique for ever
    memory.heard(id, answer, beside)      # all that was really played of it so far. False if deleted
    memory.recent()                       # question and answer of the latest turns, for a prompt
    memory.own()                          # the same without what tells of a device

    await memory.days()                   # for SV-060 and the admin pages, oldest first
    await memory.read(day, wanted)
    await memory.delete_turn(day, id)     # and delete_saying(says), delete_day(day), delete_all()
    await memory.saying(says)             # the days of the turns that delete_saying() takes

Preconditions
    `zone` is the time zone of the household and `utc_ms` its clock. Both decide the day only.
    `beside` counts the characters at the end of `answer` that tell of a device, SV-032.
Invariants
    begin(), heard() and recent() never wait. recent() is kept in memory, and the disk follows.
    The store has every question that was understood, also if nothing of an answer was played.
    A turn belongs to the local day of its question and stays there, whatever the clock does.
    recent() has at most RECENT turns of the last days, and only those with an answer. So the
    latest one may still be playing. Before them are the older turns that `kept` has chosen, at
    most RECENT + 1. An empty pair stands for what is missing between them.
    A finished day is compressed once it is more than KEEP_DAYS old: at the start, and with
    the first turn of a day. A crash leaves it either as it was or compressed.
    A deleted turn never comes back, not even if its answer goes on playing.
Postconditions
    A delete is on the disk when it returns. Its turns are gone from recent() at once, and in
    the same transaction the notes that SV-060 made of their day. With a Context of SV-060 in
    the process call its deletes, because it has those notes in memory.
    A lost write is reported by the store, and recent() still has the turn until a restart.
"""
