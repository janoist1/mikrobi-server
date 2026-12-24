"""SV-071 asked interface 1. The solutions of quiz questions and riddles that a household had.

    asked = await recorded(store, household)     # one per household and store
    asked = Asked()                              # without a store, for the life of the process
    asked.add(kind, solution)
    asked.latest(kind)                           # the newest first
    await asked.delete_all()                     # for SV-060

Invariants
    All robots of a household share one object, and no other household sees it.
    add() and latest() never wait. The disk follows.
    At most KEEP of each kind are kept. The same one again becomes the newest.
"""
