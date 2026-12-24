"""What people say to the robot itself, as whole requests."""

from mikrobi.language.text import phrases

# "szia" and "csá" mean hello as well as bye. They open a conversation as a hello.
HELLO_OR_BYE = phrases("szia", "csá")
# Not "kész": children say it in games.
FAREWELLS = HELLO_OR_BYE | phrases(
    "ne figyelj", "ne figyelj tovább", "ne figyelj rám", "most ne figyelj",
    "aludj", "menj aludni", "pihenj", "pihenj le", "menj pihenni",
    "elég", "elég lesz", "ennyi", "ennyi volt", "befejeztük",
    "viszlát", "jó éjt", "jó éjszakát",
    "kapcsolj ki", "kapcsold ki magad", "hagyj békén", "ne zavarj",
    "lépj ki", "lépjél ki", "lépj ki figyelő üzemmódból", "lépjél ki figyelő üzemmódból",
)  # fmt: skip
# They end the listening, but no conversation: a policeman says them in a game of pretend.
STOPS = phrases("csend", "stop", "állj", "hagyd abba", "elég volt")

# Not "mondd el még egyszer", which may want a whole tale, and not a bare "nem értettem", which
# may want other words. The model gets both.
SAY_AGAIN = phrases(
    "mondd még egyszer", "mondjad még egyszer", "mondd mégegyszer", "mondd újra", "mondd megint",
    "mondanád még egyszer", "ismételd", "ismételd meg", "ismételjed meg", "ismételd meg még egyszer",
    "megismételnéd", "megismételed", "meg tudnád ismételni", "meg tudod ismételni",
    "mit mondtál", "mit mondtál az előbb", "az előbb mit mondtál", "hogy mondtad",
    "nem hallottalak",
)  # fmt: skip
# May stand beside it, and alone they ask for nothing here.
BESIDE_AGAIN = phrases(
    "nem értettem", "nem értettem jól", "nem jól értettem", "nem értem", "nem hallottam",
    "nem hallottam jól", "nem jól hallottam", "nem hallom", "bocsánat", "bocs", "légy szíves",
    "légyszíves", "na", "jó", "és", "de", "azt", "ezt", "amit mondtál", "amit az előbb mondtál",
    "lassabban", "mi", "jaj", "mert", "kérlek szépen",
)  # fmt: skip
LOUDNESS = phrases(
    "hangosabban", "halkabban", "egy kicsit", "kicsit", "egy picit", "picit", "beszélj",
)  # fmt: skip
AGAIN = "Mondd még egyszer!"
SLOWER = "lassabban"
