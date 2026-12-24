# How long the robot waits for more words

SV-083. The numbers are in one table, `src/mikrobi/media/endpoint/policy.py`. This page has what another server needs to copy them: the rules, the words and the effect.

## Rules

1. Name the situation once, when the microphone opens. The first that fits counts:
   - a running quiz or riddle, from the model's report. A quiz whose solution has a number in it counts as a riddle
   - the last sentence of the robot is a riddle ("Mi az?") or a sum ("Mennyi három meg négy?")
   - pretend: one of the last six requests asked for it ("Játsszuk azt, hogy ...")
   - the last sentence of the robot is a question without a question word and without "vagy": yes/no
   - a tale of the robot ended with any other question: together
   - otherwise talk
2. Judge the words so far at each partial result. What follows the last "várj" or "jaj" is judged alone for the short holds:
   - the last words ask for time ("várj", "gondolkodom", "ööö"): 4500 ms, whatever comes before them
   - the sentence cannot end here ("és", "mert", "huszon", a comma, three dots): at least 1800 ms
   - in a quiz or riddle the whole text is "nem tudom", "feladom", "segíts", "állj" or the right answer: 600 ms. Together only "állj" and its like. In talk none of them, because "Nem tudom ... hogy hívják" goes on
   - a whole move in a game ("B3", "fent jobbra", two cards) or an order such as "hangosabban": 960 ms
   - "igen" after a yes/no question: 800 ms, also after an offer in a game ("Adjak tippet?"). "Nem": 1200 ms, but in a game the full hold, so that "Nem... várj, a kutya!" stays one turn
   - any other sentence: 960 ms in talk and after a yes/no question, 1800 in a quiz, 2500 in a riddle, 2000 together
3. Compare an answer with the solution without case, accents, punctuation, "a", "az", "egy", "szerintem" and thinking words, and with numbers as digits.
4. A number that ends in a ten, "száz" or "ezer", also in digits ("20"), is never final. It gets no short hold, even if it is the solution.
5. The holds of 450, 600 and 800 ms need text that reaches the end of the voice within 32 ms. Up to 150 ms it gets 960 ms, beyond that the hold of the situation.
6. A recognizer that never settles ends the wait after 2500 ms, but at least 500 ms after the hold itself.
7. Without any voice the upload ends after 8 s, and after 15 s in a game or together.
8. If nothing but thinking words is left at the end, ask no model and count nothing. Listen again. The question stays open.

## Measured

Simulated speech, `tests/sv_083/test_pauses.py`: pauses in steps of 20 ms, all phases of the 32 ms windows, a recognizer that is 300 ms behind. All values in ms. The test fails if this table is out of date.

| Situation and words before the pause | Longest pause that survives, old | New | Longest wait after the last word, old | New |
|---|---|---|---|---|
| talk, a sentence | 940 | 940 | 988 | 988 |
| yes/no question, a sentence | 940 | 940 | 988 | 988 |
| yes/no question, "igen" | 940 | 780 | 988 | 828 |
| yes/no question, "nem" | 940 | 1200 | 988 | 1244 |
| quiz, a sentence | 940 | 1820 | 988 | 1852 |
| riddle or sum, a sentence | 940 | 2520 | 988 | 2556 |
| pretend or tale together, a sentence | 940 | 2000 | 988 | 2044 |
| talk, "... és" | 1820 | 1820 | 1852 | 1852 |
| riddle, "... és" | 1820 | 2520 | 1852 | 2556 |
| anywhere, "várj" | 940 | 4500 | 988 | 4540 |
| riddle, "gondolkodom" | 940 | 4500 | 988 | 4540 |
| riddle, "ööö" | 1820 | 4500 | 1852 | 4540 |
| sum, "húsz" | 940 | 2520 | 988 | 2556 |
| talk, "nem tudom" | 940 | 940 | 988 | 988 |
| riddle, "nem tudom" | 940 | 600 | 988 | 636 |
| riddle, the right answer | 940 | 600 | 988 | 636 |
| riddle, "fent jobbra" | 940 | 940 | 988 | 988 |
| anywhere, "stop" | 460 | 460 | 508 | 508 |

## Not proven

No real child, microphone or recognizer took part. The recognizer may report the end of a word later or earlier than the voice detector. Then rule 5 makes the short holds longer, and never shorter.
In talk no words got a shorter hold than before, except a bare "igen" after a yes/no question.
