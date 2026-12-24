"""SV-071 game interface 1. Quiz and riddles: the model leads, the server remembers.

    game.about(text, answer)     # whether a request is about a game, so that the model gets a note
    game.stops(text)             # "enough", while one runs
    game.note()                  # what the model has to know, beside the request
    game.commit(tag)             # after the reply was played to its end
    game.skip()                  # instead, if the reply was only about something else (SV-032)

    tags = Tags()                # one per reply
    for piece in tags.feed(text): ...   # words to say, or None where a report begins
    tags.latest                  # the last whole report, or None

The model ends a reply in a game with a report that nobody hears:

    [[quiz|question|solution|result]]    result: right, wrong or open
    [[riddle|question|solution|result]]
    [[over|||result]]

It writes them in the language of the robot. language/hu/game.py has the words. Those for a quiz
and a riddle are also stored beside each solution, so a change there would lose what was asked.

Invariants
    Nothing of a report is ever spoken, stored or shown, also if it never closes or if the model
    is careless with the brackets.
    A report only counts for a reply that was played to its end. After a cancel the note says so.
    A question counts once, when it closes. A malformed report changes nothing.
    A game ends with "enough", a tale, a report, two replies without one, or the conversation.
    What was asked belongs to the household. The model is told, but nothing can stop it from
    asking the same again.
"""
