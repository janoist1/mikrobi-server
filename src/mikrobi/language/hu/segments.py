"""Where a sentence cannot end. Small letters."""

FUNCTION_WORDS = frozenset(
    "a az egy és s meg hogy de mert vagy ha is nem már még csak the ez az e".split()
)
"""No segment ends on these, and an ordinal may follow them."""
MONTHS = frozenset(
    "január február március április május június július augusztus szeptember október "
    "november december jan febr feb márc már ápr máj jún júl aug szept okt nov dec".split()
)
ABBREVIATIONS = frozenset(
    "dr ifj id özv prof mr mrs ms sz szt st kb ún pl ill vö ld tel u br gr kr bp krt ker "
    "hiv ua uő évf ezr alez szds őrm kft bt zrt nyrt kkt".split()
)
"""A dot after these belongs to the word, whatever follows."""
BEFORE_NUMBER = MONTHS | {"max", "min", "old", "bek", "em", "fsz"}
"""A dot after these belongs to the word if a number follows."""
LETTER_WORDS = "őó"
"""Words of one letter. Any other letter with a dot is an initial."""
