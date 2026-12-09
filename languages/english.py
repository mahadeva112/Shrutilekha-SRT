"""English. Germanic, Latin script.

Data only: no logic lives in this package. transcribe.py reads these tables
and applies the same segmentation rules to every language.

English is not an output language of the form, but it is what auto-detect
returns for an English talk, and the subtitling convention for it is the one
the other tables encode: a line or cue does not end on a word that opens the
phrase after it ("the", "of", "and", "my"). Every word here is one that
cannot close a phrase in ordinary speech; words that can ("that", "this",
"it", "you", "her", the auxiliaries) are left out, because ending on them is
often right ("I told her", "yes it is").
"""

KEY    = "eng"
SCRIPT = "latn"
CODES  = ("en", "eng")

# English writes its genitive and contractions onto the word ("friend's",
# "it's"), so no free-standing word completes the one before it.
BIND_BACK = ()

BIND_FWD = (
    # articles and possessive determiners
    "a", "an", "the", "my", "your", "our", "their", "his", "its",
    # coordinating and subordinating conjunctions
    "and", "but", "or", "nor", "because", "if", "unless", "although",
    "though", "whereas", "whether", "since", "while", "whenever", "wherever",
    # prepositions
    "of", "to", "in", "on", "at", "for", "with", "from", "by", "into",
    "onto", "upon", "about", "towards", "toward", "through", "between",
    "among", "without", "within", "during", "under", "across",
    "against", "beyond", "despite",
    # subject pronouns: always followed by their verb
    "i", "we", "they", "he", "she",
)
