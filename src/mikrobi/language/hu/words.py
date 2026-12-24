"""What rules about any request share. Without accents, but for ROBOT_NAMES."""

from mikrobi.language.text import folded, phrases

ROBOT_NAMES = frozenset({"robi", "mikrobi", "robika", "robot"})
"""As they are written, in small letters."""
NAMES = phrases(*ROBOT_NAMES)

# What every rule about a plain answer knows, without accents. Each feature adds its own words.
YES = frozenset(folded("igen ja aha ühüm jó oké ok rendben persze naná hogyne kérem jöhet mehet"))
NOT = frozenset(folded("ne nem se sem"))

POLITE = NAMES | phrases("kérlek", "légyszi", "akkor", "oké", "köszi", "kösz", "köszönöm")
# After the command "jó" and "na" change the meaning ("elég jó"), so they only lead.
ADDRESSES = phrases("hé", "hej", "figyelj", "figyi", "halló", "te")
LEADS = (
    POLITE
    | phrases("na", "jó", "jól van", "rendben", "most már", "mondom hogy")
    | {pair for name in NAMES for call in ADDRESSES for pair in (call + name, name + call)}
)
