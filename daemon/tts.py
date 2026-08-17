"""Sentence chunking and speech synthesis."""

ABBREVIATIONS = {
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "st",
    "vs", "etc", "eg", "ie", "e.g", "i.e", "approx", "fig", "no",
}
TERMINATORS = ".!?"


class Chunker:
    """Accumulates streamed text and yields speakable sentences.

    A sentence ends at a terminator followed by whitespace, unless the
    terminator belongs to an abbreviation, a decimal, or an ellipsis.
    Chunks shorter than `min_chars` keep accumulating so speech isn't choppy.
    """

    def __init__(self, min_chars=25):
        self.min_chars = min_chars
        self._buf = ""

    def feed(self, text):
        self._buf += text
        while True:
            cut = self._boundary()
            if cut is None:
                return
            chunk = self._buf[:cut].strip()
            self._buf = self._buf[cut:].lstrip()
            if chunk:
                yield chunk

    def flush(self):
        chunk, self._buf = self._buf.strip(), ""
        return chunk

    def _boundary(self):
        """Index to cut at, or None if no complete sentence is buffered yet."""
        for i, ch in enumerate(self._buf):
            if ch not in TERMINATORS:
                continue
            # Without a following character we cannot tell "pi." from "3.14".
            if i + 1 >= len(self._buf):
                return None
            if not self._buf[i + 1].isspace():
                continue          # decimals and mid-word dots land here
            if i + 1 < self.min_chars:
                continue          # too short to speak alone
            if self._is_false_stop(i):
                continue
            return i + 1
        return None

    def _is_false_stop(self, i):
        if self._buf[i] != ".":
            return False
        if self._buf[i - 1:i + 1] == ".." or self._buf[i + 1:i + 2] == ".":
            return True           # ellipsis
        j = i - 1
        while j >= 0 and (self._buf[j].isalnum() or self._buf[j] == "."):
            j -= 1
        word = self._buf[j + 1:i].lower().rstrip(".")
        return word in ABBREVIATIONS
