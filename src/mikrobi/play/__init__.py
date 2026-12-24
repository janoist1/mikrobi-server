"""SV-091 games as pure rules. Nothing here waits, stores, speaks or asks a model.

    game = tictactoe.start(rng)              # the only place that takes a random source
    game, result = game.heard("fent jobbra")

mode.py has the contract that all games share, answer.py the check of an answer.

Invariants
    A state never changes. heard() gives a new one, and the caller may throw it away: the same
    words get the same answer again.
    A result is data. No sentence comes from here.
    What is not clear is never guessed. It becomes a note for the model.
    The words of a language are in language/hu/play.py.

This package and language/hu/play.py contain selected rules and word lists of
core/kids/games.py, core/kids/quiz.py, core/kids/listener.py and core/utils/humor.py of the
ai-robot fork at 8829da6777df3da16b29e4b9e612287e2954be62 (provenance records kids-game-rules,
kids-answer-rules, kids-number-words and riddle-answer-rules). Modified for Mikrobi: states
without a connection, a clock, sentences or an age, one walk through a sentence for every game,
and doubt where the old rules decided.

MIT License

Copyright (c) 2025 xinnan-tech

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
