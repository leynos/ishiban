"""Pre-tokenize documents and literal queries without native connection handles."""

import re
import typing as typ

from sqlitefts import Tokenizer, fts5

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class _Words(Tokenizer):
    """Split identifiers at punctuation and normalize Unicode case."""

    _pattern = re.compile(r"[^\W_]+")

    def tokenize(self, text: str) -> cabc.Iterator[tuple[str, int, int]]:
        """Emit sqlitefts byte spans, for example two tokens for turn-end.

        Yields
        ------
        tuple
            Folded text with original UTF-8 offsets.
        """
        offset = 0
        end = 0
        for match in self._pattern.finditer(text):
            start = offset + len(text[end : match.start()].encode())
            offset = start + len(match[0].encode())
            end = match.end()
            yield match[0].casefold(), start, offset


_TOKENIZER = fts5.FTS3TokenizerAdaptor(_Words())


def document(text: str) -> str:
    """Prepare the FTS5 document, for example splitting owner/repo.

    Returns
    -------
    str
        Space-separated searchable tokens.
    """
    tokens = _TOKENIZER.tokenize(text, fts5.FTS5_TOKENIZE_DOCUMENT)
    return " ".join(word for word, _, _ in tokens)


def expression(text: str) -> str:
    """Quote literal terms so, for example, OR cannot introduce syntax.

    Returns
    -------
    str
        An implicit conjunction or a non-matching empty phrase.
    """
    tokens = _TOKENIZER.tokenize(text, fts5.FTS5_TOKENIZE_QUERY)
    return " ".join(f'"{word}"' for word, _, _ in tokens) or '""'
