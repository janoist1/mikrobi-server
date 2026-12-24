"""SV-079. The language that the robot speaks, chosen once for the process.

    from mikrobi.language import pack       # pack.replies.CALLED

MIKROBI_LANGUAGE names it, "hu" if it is not set. Any other value stops the start. There is one
pack so far. A second one is a package beside hu/ with the same names, and a choice here.

hu/ holds, by subject, what the robot says, the words it listens for and the grammar behind them.
The names in it are English. It imports nothing of the server but text.py.
text.py and request.py know no language. What needs the words of the pack is not in text.py,
because the pack itself is built with that.

hu/endpoint.py, hu/requests.py, hu/words.py, request.py and text.py contain selected rules and
word lists of core/providers/asr/turn_end.py and core/utils/exit_phrases.py of the ai-robot fork
at d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance records endpoint-rules and
dialogue-exit-rules). Modified for Mikrobi, as media/endpoint/kind.py and dialogue/turn/intent.py
tell. hu/tale.py and hu/tempo.py contain those of core/utils/story_mode.py at the same revision
(record story-policy), modified as dialogue/story/__init__.py tells.
From the same revision hu/numbers.py, hu/grammar.py and hu/home.py have parts of
plugins_func/functions/home_control_core.py (home-control-formatting), modified as
tools/home/speech.py tells, and hu/segments.py of core/providers/tts/base.py (tts-segmentation).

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

from os import getenv

from mikrobi.language import hu as pack

__all__ = ["pack"]

if getenv("MIKROBI_LANGUAGE", "hu") != "hu":
    raise ValueError("MIKROBI_LANGUAGE must be hu, there is no other language pack")
