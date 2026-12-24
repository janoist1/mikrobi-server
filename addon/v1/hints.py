"""What people often say to the robot, as hints for the recognizer.

On the robot's microphone the recognizer heard "ne félj egy viccet" for "mesélj egy viccet" and
"megy aludni" for "menj aludni". With these hints it heard both right, and more gain changed
nothing. Product vocabulary only: names of people and devices come from their own scope.
"""

from mikrobi.providers.asr.phrases import Source

HINTS = Source(
    10,
    (
        *("Mikrobi", "Robi", "Figyelj, Robi"),
        *("mesélj egy mesét", "mesélj egy viccet", "mesélj egy rövid mesét", "folytasd a mesét"),
        *("mondj egy viccet", "mondj egy verset", "kérdezz tőlem", "játsszunk"),
        *("találós kérdés", "mondj egy találós kérdést", "kvízezzünk", "amőbázzunk"),
        *("nem tudom", "segíts egy kicsit", "mi a megfejtés", "következő kérdés"),
        *("menj aludni", "jó éjszakát", "ne figyelj", "elég volt", "viszlát"),
        *("hangosabban", "halkabban", "hangosabban beszélj", "legyen fél hangerő"),
        *("mondd újra", "mondd még egyszer", "beszélj lassabban", "beszélj gyorsabban"),
        *("hány óra van", "milyen nap van ma", "milyen idő lesz ma", "milyen idő lesz holnap"),
        *("hány százalékon van az akkud", "hány százalékon az akkud", "mennyi az akkumulátorod"),
        *("jegyezd meg", "mire emlékszel", "felejtsd el"),
    ),
    None,
)
