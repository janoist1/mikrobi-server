"""What people ask the robot about itself: its volume and its battery. No model decides.

hearing.py is for the owner's page only (SV-033).

    find(text)              # Volume, Battery, Level, or None for every other sentence
    commands(hands)         # a Dialogue.command for one connected robot

Invariants
* speech.py knows a closed set of words. One word outside of it makes a sentence a question for
  the model, so "halkabban beszélj a kutyáról" and "vedd le a tévét" are no orders.
* A change is absolute on the wire. The robot is asked for its present volume first. That read is
  also the readback of a change whose outcome nobody knows (contracts/tools/base).
* What is said afterwards is what the robot has reported, never what was only asked for.
* "Folytasd hangosabban" also goes on with a tale (GoOn), but only if the volume is as asked.
  So does "mesélj egy mesét lassabban és halkabban" with a new one and a tempo (SV-077). Every
  word of the rest has to be known, or the sentence is no order.
  "Mondd még egyszer hangosabban" says the last answer again in the same way (SV-075).
* A robot without the tool gets an answer that tells how it is done by hand.
"""
