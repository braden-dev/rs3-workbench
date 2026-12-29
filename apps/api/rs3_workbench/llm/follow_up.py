"""Whether a question can only be understood along with the one before it.

"How do I get there?" goes on with a conversation. "How do I get to Amberfell?" begins another, and
what was looked up for the question before would only be in the way. When in doubt it is a new one:
the model has read what was said, and can look things up again.
"""

import re

MAX_WORDS = 14
MAX_FRAGMENT_WORDS = 5

# What it may open with, whatever it is about.
_OPENING = re.compile(
    r"^(?:(?:ok|okay|so|well|then|also|thanks|thank you|and|but|or)\b[\s,.!]*)+", re.IGNORECASE
)
# Too little to be about anything by itself.
_FRAGMENT = re.compile(
    r"(?:why(?: not)?|how(?: so| come)?|when|where|who|which(?: ones?)?|what (?:else|then|for)"
    r"|how (?:much|many|long|far|often)|anything else|is that all|are you sure|really"
    r"|(?:tell me )?more|go on|yes|no|sure|please|yes please)(?: exactly| now| then)?\W*",
    re.IGNORECASE,
)
# "And the bridge?", "What about the northern one?", but not "And how do I train Hunter?"
_GOES_ON = re.compile(
    r"^(?:(?:what|how) about\b|(?:and|but|or)\s+(?!(?:who|what|when|where|why|which|how|do|does|did"
    r"|is|are|was|were|can|could|will|would|should|must|may|am|have|has|had|i|tell|show|find)\b))",
    re.IGNORECASE,
)
# Words that point back to something. But they may only fill a place in the sentence: "is there a
# shop", "is it worth training Farming", "a quest that gives experience".
_POINTS_BACK = re.compile(
    r"(?<!is )(?<!are )(?<!was )(?<!were )\bthere\b(?!['’]?s\b|\s+(?:is|are|was|were|any|an?)\b)"
    r"|\b(?:them|they|he|she|him|her|his|hers|their|theirs|its|this|these|those)\b"
    r"|\bit\b(?!['’]?s\s+(?:worth|possible|better|true)\b)"
    r"(?!\s+(?:worth\s+\w+ing|(?:\w+\s+){0,2}to|true|\w+ (?:that|if))\b)"
    r"|\bthat\s*(?:$|[?.!,;])|\b(?:about|do|does|is|was|in|to|of|at|on|for|from|with|get|use|make"
    r"|need|like|than|after|before|did|can) that\b"
    r"|\b(?:the|that|which|other|first|second|last) ones?\b"
    r"|\bthe (?:same|others?|latter|former)\b",
    re.IGNORECASE,
)
# A name of its own, as in "How do I get to Amberfell, and what do I need there?" The word that a
# sentence begins with doesn't show whether it is one.
_NAME = re.compile(r"(?<![.?!]\s)(?<!^)\b(?!I\b|RS3?\b|GE\b|XP\b)[A-Z][\w'’-]+")


def is_follow_up(question: str) -> bool:
    text = " ".join(question.split())
    if _FRAGMENT.fullmatch(_OPENING.sub("", text)):
        return True
    words, name = len(text.split()), _NAME.search(text)
    if back := _POINTS_BACK.search(text):
        return words <= MAX_WORDS and (name is None or back.start() < name.start())
    return words <= MAX_FRAGMENT_WORDS and name is None and bool(_GOES_ON.match(text))
