from couchside.core.lyrics import LyricLine
from couchside.core.lyrics_text import is_english, romanize


def test_romanize_punjabi_lines():
    assert romanize("ਹਾਏ, ਨੀ old film ਵਰਗੀ ਏ") == "hae, ni old film vargi e"
    assert romanize("ਪਤੰਗ ਦੇ ਵਾਂਗੂ ਨੀ ਤੂੰ ਘੁੰਮੇ ਸਾਰਾ park") == "patang de vangu ni tun ghumme sara park"
    assert romanize("ਮਿੱਠੀਆਂ ਗੱਲਾਂ ਤੋਂ ਪਤਾ green tea ਦਾ ਐ ਪੈਂਦਾ") == "mitthian gallan ton pata green tea da ai painda"


def test_romanize_other_scripts():
    assert romanize("तुम कहाँ हो") == "tum kahan ho"
    assert romanize("हैं") == "hain"
    assert romanize("Привет, как дела") == "Privet, kak dela"


def test_romanize_leaves_latin_alone():
    assert romanize("Café déjà vu — señor") == "Café déjà vu — señor"
    assert romanize("") == ""
    assert romanize("♪") == "♪"


def lines(*texts):
    return [LyricLine(float(i), t) for i, t in enumerate(texts)]


def test_is_english():
    assert is_english(lines("Alas, my love, you do me wrong", "To cast me off discourteously",
                            "For I have loved you well and long"))
    assert not is_english(lines("ਹਾਏ, ਨੀ old film ਵਰਗੀ ਏ", "ਨੀ ਤੇਰਾ ਕੋਈ ਮੁਕਾਬਲਾ ਨਹੀਂ"))
    assert not is_english(lines("¿Qué es poesía?, dices mientras clavas en mi pupila",
                                 "tu pupila azul. ¿Qué es poesía? Poesía eres tú"))
    # romanized Punjabi
    assert not is_english(lines("hae, ni old film vargi e", "ni tera koi mukabla nahin"))
    assert not is_english([])


def test_romanize_inherent_vowels():
    # the unwritten "a": at the start of a word before another consonant, and before a nasal
    assert romanize("ਨੀ ਤੇਰਾ ਕੋਈ ਮੁਕਾਬਲਾ ਨਹੀਂ") == "ni tera koi mukabla nahin"
    assert romanize("ਹੋਸ਼ ਕਿੱਥੇ ਰਹਿੰਦੀ") == "hosh kitthe rahindi"
    assert romanize("ਰੰਗ ਤੇਰਾ") == "rang tera"
    assert romanize("ਬੋਤਲੇ") == "botle"          # mid-word: no extra vowel
    assert romanize("ਕੰਮ") == "kamm"
    assert romanize("रंग") == "rang"


def test_text_without_words_is_not_english():
    assert not is_english(lines("1 2 3", "♪ ♪ ♪", "..."))
    assert not is_english([])
