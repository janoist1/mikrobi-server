"""Only for story, game and tools/robot, until SV-079 has moved their words. Then delete it."""

from mikrobi.language import pack
from mikrobi.language.request import is_request as is_request
from mikrobi.language.text import Words as Words
from mikrobi.language.text import clauses as clauses
from mikrobi.language.text import folded as folded
from mikrobi.language.text import phrases as phrases
from mikrobi.language.text import without as without

ADDRESSES = pack.words.ADDRESSES
NAMES = pack.words.NAMES
NOT = pack.words.NOT
POLITE = pack.words.POLITE
YES = pack.words.YES
