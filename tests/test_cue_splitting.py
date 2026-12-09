import unittest

import transcribe as T


def spoken(text, word=0.30, step=0.38, pause=0.70):
    """Word timings for ``text``; "|" marks a pause the speaker made."""
    words, t = [], 0.0
    for tok in text.split():
        if tok == "|":
            t += pause
            continue
        words.append(T._Word(tok, t, t + word, None))
        t += step
    return words


SPEECH = ("আমি আজ সকালে বাজারে গিয়েছিলাম | তারপর বন্ধুর সাথে দেখা হল | "
          "আমরা অনেক গল্প করলাম আর চা খেলাম")


class PauseChunkingTest(unittest.TestCase):

    def test_no_cue_spans_a_pause(self):
        for lines in (1, 2):
            for cue in T.build_cues(spoken(SPEECH), 15, lines, 4.0):
                words = cue[4]
                gaps = [b[1] - a[2] for a, b in zip(words, words[1:])]
                self.assertTrue(all(g < 0.5 for g in gaps), (lines, cue[3]))

    def test_two_lines_gives_one_cue_per_spoken_phrase(self):
        cues = T.build_cues(spoken(SPEECH), 15, 2, 4.0)
        self.assertEqual([c[3] for c in cues], [
            "আমি আজ সকালে\nবাজারে গিয়েছিলাম",
            "তারপর\nবন্ধুর সাথে দেখা হল",
            "আমরা অনেক গল্প\nকরলাম আর চা খেলাম",
        ])


def timed(phrases, in_phrase, pause, word=0.30):
    """Word timings for ``phrases`` (a list of phrases, each a list of words).

    Gaps inside a phrase cycle through ``in_phrase``, so the speaker's rhythm
    wobbles the way real speech does; ``pause`` separates the phrases. Returns
    the words and the word indices at which a phrase starts."""
    words, starts, t, k = [], [], 0.0, 0
    for p, phrase in enumerate(phrases):
        if p:
            t += pause
            starts.append(len(words))
        for i, tok in enumerate(phrase):
            if i:
                t += in_phrase[k % len(in_phrase)]
                k += 1
            words.append(T._Word(tok, t, t + word, None))
            t += word
    return words, starts


def boundaries(cues):
    """Word indices at which each cue after the first starts."""
    out, n = [], 0
    for cue in cues[:-1]:
        n += len(cue[4])
        out.append(n)
    return out


class PauseMeasurementTest(unittest.TestCase):
    """What counts as a pause is measured from the speaker, in every language."""

    # Slow, deliberate delivery: in-phrase gaps up to 0.22s, pauses of 0.45s
    # at only a few of the gaps. The old 85th-percentile rule took the 0.22s
    # rhythm wobble for a pause and cut "তারপর" | "আমি বাড়ি ফিরে এলাম".
    SLOW = [0.0, 0.05, 0.09, 0.12, 0.15, 0.22, 0.07, 0.11]

    PHRASES = {
        "bn": ["আমি আজ সকালে বাজারে গিয়েছিলাম", "তারপর বন্ধুর সাথে দেখা হল",
               "আমরা অনেক গল্প করলাম আর চা খেলাম", "তারপর আমি বাড়ি ফিরে এলাম"],
        "hi": ["आज सुबह मैं बाज़ार गया था", "वहाँ मेरी मुलाक़ात एक पुराने दोस्त से हुई",
               "हमने साथ में चाय पी और बहुत बातें कीं", "फिर मैं घर लौट आया"],
        "ta": ["இன்று காலை நான் சந்தைக்குப் போனேன்", "அங்கே என் பழைய நண்பரைச் சந்தித்தேன்",
               "நாங்கள் ஒன்றாக டீ குடித்தோம்", "பிறகு நான் வீட்டுக்குத் திரும்பினேன்"],
        "en": ["this morning I went to the market", "there I ran into an old friend",
               "we had tea together and talked", "then I came back home"],
    }

    def test_slow_speaker_is_cut_only_where_they_paused(self):
        for lang, phrases in self.PHRASES.items():
            words, starts = timed([p.split() for p in phrases], self.SLOW, 0.45)
            cues = T.build_cues(words, 60, 2, 7.0, "1", 0, 0, lang)
            self.assertEqual(boundaries(cues), starts, (lang, [c[3] for c in cues]))

    def test_speaker_who_pauses_after_every_few_words_gets_every_pause(self):
        # Short, emphatic phrases: pauses at nearly half the gaps, which put
        # the old percentile inside the pauses themselves.
        for lang, text in (
                ("hi", "देखिए | यह बात | बहुत ज़रूरी है | आप सुनिए | ध्यान से | "
                       "फिर समझिए | क्या हो रहा है | हमारे साथ"),
                ("en", "look | this is | very important | listen | carefully | "
                       "then think | what is happening | to us")):
            phrases = [p.split() for p in text.split(" | ")]
            words, starts = timed(phrases, [0.01, 0.03, 0.02], 0.30, word=0.22)
            cues = T.build_cues(words, 60, 2, 7.0, "1", 0, 0, lang)
            self.assertEqual(boundaries(cues), starts, (lang, [c[3] for c in cues]))

    def test_rapid_speaker_still_has_pauses(self):
        words, starts = timed([p.split() for p in self.PHRASES["hi"]],
                              [0.0, 0.01, 0.02, 0.0], 0.20, word=0.18)
        cues = T.build_cues(words, 60, 2, 7.0, "1", 0, 0, "hi")
        self.assertEqual(boundaries(cues), starts, [c[3] for c in cues])


class MeaningfulCutTest(unittest.TestCase):

    def test_reading_speed_judges_the_phrase_not_its_first_words(self):
        # Quick first words, drawn-out ending: the prefix runs over 17 cps,
        # the phrase as a whole does not, so it stays one cue.
        words, t = [], 0.0
        for tok, dur in (("आज", 0.12), ("सुबह", 0.14), ("मैं", 0.10),
                         ("बाज़ार", 0.20), ("गया", 0.35), ("था", 0.55)):
            words.append(T._Word(tok, t, t + dur, None))
            t += dur + 0.01
        cues = T.build_cues(words, 42, 2, 6.0, "1", 17.0, 0, "hi")
        self.assertEqual(len(cues), 1, [c[3] for c in cues])

    def test_sentence_opening_particle_stays_with_its_sentence(self):
        # "तो" after a danda is "so", opening the next sentence — not the
        # enclitic that completes the word before it.
        words, t = [], 0.0
        for tok in "मैं पूरी तरह अनुभव करना चाहती हूँ। तो अपनी क्रियाओं के अलावा".split():
            words.append(T._Word(tok, t, t + 0.30, None))
            t += 0.34
        for punct in ("1", "0"):
            cues = T.build_cues(words, 42, 2, 6.0, punct, 0, 0, "hi")
            self.assertTrue(cues[1][3].startswith("तो"), (punct, [c[3] for c in cues]))

    def test_english_cue_does_not_end_on_a_function_word(self):
        words, t = [], 0.0
        for tok in ("this morning I went to the market and bought some fresh "
                    "vegetables for the whole family").split():
            words.append(T._Word(tok, t, t + 0.25, None))
            t += 0.29
        for budget in ((15, 1), (20, 1), (32, 2)):
            for cue in T.build_cues(words, budget[0], budget[1], 6.0, "1", 0, 0, "en")[:-1]:
                last = cue[3].split()[-1]
                self.assertFalse(T._binds_fwd(last, "en"), (budget, cue[3]))

    def test_short_clip_is_judged_against_the_whole_talk(self):
        # A clip holding three words has too few gaps to measure; with the
        # transcript-wide profile its 0.30s pause still splits it.
        words, _ = timed([p.split() for p in PauseMeasurementTest.PHRASES["hi"]],
                         [0.0, 0.01, 0.02, 0.0], 0.30, word=0.18)
        clip = [w for w in words if words[4].start <= w.start < words[9].start]
        pauses = T._pause_profile(words)
        alone = T.build_cues(clip, 60, 2, 7.0, "1", 0, 0, "hi")
        pooled = T.build_cues(clip, 60, 2, 7.0, "1", 0, 0, "hi", pauses=pauses)
        self.assertEqual(len(alone), 1)
        self.assertEqual(len(pooled), 2, [c[3] for c in pooled])


class WrapTest(unittest.TestCase):

    def test_phrase_moves_to_the_free_line_whole(self):
        self.assertEqual(T.wrap("वह घर जा रहा है", 8, 2, "hi"), "वह घर\nजा रहा है")

    def test_cue_gets_the_number_of_lines_asked_for(self):
        text = "आपको देखना होगा कि आप सच में यही करना चाहते हैं"
        for lines in (1, 2, 3):
            self.assertEqual(len(T.wrap(text, 60, lines, "hi").splitlines()), lines)

    def test_lines_are_balanced_not_filled(self):
        a, b = T.wrap("আমরা অনেক গল্প করলাম আর চা খেলাম", 60, 2, "bn").splitlines()
        self.assertLessEqual(abs(T._vlen(a) - T._vlen(b)), 6)

    def test_short_cue_stays_on_one_line(self):
        self.assertEqual(T.wrap("मेरी बहन", 60, 3, "hi"), "मेरी बहन")

    def test_line_never_opens_with_a_phrase_completing_word(self):
        for lines in (2, 3):
            for line in T.wrap("वह घर जा रहा है और खाना खा रहा है", 60, lines, "hi").splitlines()[1:]:
                self.assertFalse(T._binds_back(line.split()[0], "hi"), line)

    def test_single_line_still_overflows_rather_than_orphaning(self):
        self.assertEqual(T.wrap("वह घर जा रहा है", 8, 1, "hi"), "वह घर जा रहा है")


if __name__ == "__main__":
    unittest.main()
