"""SV-060 family context interface 1. What a household asked for, and short notes on its days.

    context = await known(store, household, memories, asked)   # one per household

    context.block(place)                 # facts and notes for the prompt of that robot, or ""
    await context.add(text)              # a fact. change(n, text) and delete_fact(n) by number
    await context.forget(text, gone)     # by voice: a fact, or a few turns of yesterday and today
    await context.reach(text)            # how many turns and notes say it
    await context.digest(ask)            # make the notes of one finished day, if one is due
    await context.again(place, day)      # have the notes of that day made anew
    await context.change_note(place, n, text)   # delete_note, delete_turn, delete_day, delete_everything
    context.gone = forget                # told of each robot as a deletion begins and ends

    command = commands(context, forgot)  # "jegyezd meg, hogy ...", "felejtsd el, hogy ..."
    command(text)                        # None, or the work that ends with what to say

Preconditions
    `memories` has the Memory of every robot of the household by its place, and of nobody else.
    `asked` is that of SV-071 for the household.
    A process that has a Context deletes turns, days and everything through it.
    digest() runs once at a time. settled() comes before the store closes.
Invariants
    A fact belongs to the household and is told to all of its robots. Turns and notes belong
    to one robot. Nothing here can name another household.
    A fact is only what somebody asked to be kept, by voice or as the owner. What the model
    writes becomes a note, never a fact.
    All facts fit into FACTS_BYTES, and one more is refused. Each one is in every prompt that has
    room for them all. Beside a very long question or note of the server there may be none.
    block() never waits, is at most BLOCK_BYTES of JSON and says that it is data. The notes
    get what the facts leave, and with them at most half of the room: the first note of each day
    before the second of any, then the newest. Each has its day, and a fact the day it was told. It has notes of the last TOLD_DAYS days. Older ones stay in the store.
Digests
    A day is due once it is over at the household, if it is one of the last MADE_DAYS or was
    asked for again. The newest is first. It has at most NOTES notes.
    The notes and the mark that the day is done are one transaction, so a finished day is
    never paid for again. Each request is counted before it is sent, and a day gets at most
    ATTEMPTS. `ask` raises Refused if it has sent nothing, and that does not count.
    Notes are dropped if anything of the household was deleted while the model wrote.
Deletion
    Whatever deletes a turn deletes all notes of its day in the same transaction, whoever made
    them out of what. If turns of the day are left, its notes are made anew from those, but only
    of a day that is due by its age.
    Deleting a fact also deletes each stored turn and note that says it: all its words but the
    little ones, in any order, the long ones with any ending. They have to be in the question or
    in one sentence of the answer. The fact goes last, so after a failure it is still listed and
    can be deleted again. A fact of one word deletes only itself.
    By voice exactly one fact has to fit, and what says the order goes as well as what says the
    fact. Without a fact at most FEW turns go, and only if nothing older than yesterday says it.
    Otherwise nothing is deleted. A cancelled turn does not stop a deletion that has begun.
    A statement in quite other words, or one that several turns make only together, is not found.
    Every deletion of turns also reaches the last tale that SV-027 keeps in memory. Deleting
    everything also deletes the solutions of the riddles that the household had.
    A fact is corrected with change() and a note with change_note(). They delete nothing else.
    From its first moment no prompt has what a deletion takes, however long the store needs. No
    note of the robots that it may reach is told until it is over.
    A deletion that has begun ends, also if its caller is cancelled. settled() waits for it.
"""
