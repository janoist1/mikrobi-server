"""SV-031 story interface 1. Whether a tale is wanted, and how it is told. No I/O, no state of a turn.

    asks_tale(text)                 # "Mesélj egy mesét a rókáról!"
    told(text, exchanges)           # what was heard of the tale that this request goes on with
    tempo.adjust(text, ...)         # "lassabban", for this conversation
    tempo.style(tale=True)          # rate and pause for SV-015

A tale is a property of one reply. Nothing has to be switched off: the next request is judged
alone, so a tale ends with it unless it asks to go on. What can be continued is read from the
exchanges that were really played, so it is the same after a cancel, a reconnect and a restart.
"Mesélj a Holdról!" wants facts and stays an ordinary answer.

The rules see whole words without accents and marks. What they do not know is no request for a
tale, and the model then answers in the ordinary voice and length.

tale.py and tempo.py contain selected rules and values of core/utils/story_mode.py of the ai-robot
fork at d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record story-policy). Modified for
Mikrobi: word sequences instead of regular expressions, one more condition for a tale ("mesélj"
alone is not enough), continuation from played text, and no panel override yet (SV-030).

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
