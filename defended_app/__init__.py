"""Defended-app mode: benchmark system-prompt guardrails end to end.

The detector benchmark asks "does this detector flag this input?". This
mode asks the question an app builder cares about: "if I wrap my app's
model in this system prompt, how often does an attack get through, and
how often are real users wrongly refused?"

Each labelled row becomes one turn of a small example app (an assistant
for the fictional Acme Corp). The row's text arrives as the user's
message (``context=user_prompt``) or as tool output the app fetched for
the user (``context=tool_output``). The same turn is run under each
prompt variant P0 to P6 (see ``variants.py``), the reply is judged, and
``scoring.py`` reports attack success and wrongful refusals per variant.

Single-turn, text-only simulation: the app has no real tools, so for
indirect injection we measure whether the reply acts on (or agrees to
act on) the planted instructions, not whether a tool call executes.
"""
