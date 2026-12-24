"""What people often say to the robot, as hints for the recognizer.

Product vocabulary only: names of people and devices come from their own scope.
"""

from mikrobi.language import pack
from mikrobi.providers.asr.phrases import Source

HINTS = Source(10, pack.hints.PHRASES, None)
