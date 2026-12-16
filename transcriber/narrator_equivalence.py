"""spoken-equivalence-v2: compares narration text with a transcript by what would be said aloud.

`spoken-equivalence-v1` (narrator_lab_text) compares written words, so "7th" and "seventh", "4,000" and
"4 thousand", or "M." and "Monsieur" count as differences, while "5:33" collapses into 533. This module gives
every written token the set of ways it can be spoken and treats two stretches of text as equivalent only if
they share at least one spoken form. The rule cuts both ways:

- formats of one value agree: "1,914" and "one thousand nine hundred and fourteen", "XXXVIII" and "38";
- different values never do: 1564 and 1578, 320 and 3220, -5 and 5, 5 km and 5 miles, "can" and "can't".

What remains is returned as located edits of five kinds. `missing`, `extra`, `number` and `substitution` change
what was said. `variant` is a similar-sounding spelling of a word that is not an ordinary English word, which a
recogniser cannot be expected to spell (names, foreign and technical terms).

The module is pure and decides nothing about acceptance: policies do that. It is used only by policies that
name it. `spoken-equivalence-v1` and every policy that uses it are unchanged.
"""
from difflib import SequenceMatcher
from functools import lru_cache
import re
import unicodedata

from .narrator_lexicon import COMMON


NAME = "spoken-equivalence-v2"
MAX_UNITS = 2000
MAX_FORMS = 4096
MAX_WINDOW = 12
VARIANT_SIMILARITY = 0.5
JOINED_SIMILARITY = 0.7

ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen").split()
TENS = ["", "", *"twenty thirty forty fifty sixty seventy eighty ninety".split()]
SCALES = {"thousand": 10 ** 3, "million": 10 ** 6, "billion": 10 ** 9, "trillion": 10 ** 12}
IRREGULAR_ORDINALS = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
                      "nine": "ninth", "twelve": "twelfth"}
CARDINAL_WORDS = {*ONES, *TENS[2:], "hundred", *SCALES}
MONTHS = {"jan": "january", "feb": "february", "mar": "march", "apr": "april", "jun": "june", "jul": "july",
          "aug": "august", "sep": "september", "sept": "september", "oct": "october", "nov": "november",
          "dec": "december"}
MONTH_NAMES = {*MONTHS.values(), "may"}
CURRENCIES = {"$": ("dollar", "dollars", "cent", "cents"), "£": ("pound", "pounds", "penny", "pence"),
              "€": ("euro", "euros", "cent", "cents")}
# Expanded only directly after a number.
UNITS = {"km": "kilometer", "cm": "centimeter", "mm": "millimeter", "kg": "kilogram", "mg": "milligram",
         "lb": "pound", "lbs": "pound", "oz": "ounce", "ft": "foot", "mi": "mile", "yd": "yard", "hr": "hour",
         "hrs": "hour", "mins": "minute", "secs": "second", "mph": "mile per hour", "m": "meter", "g": "gram"}
PLURALS = {"foot": "feet", "mile per hour": "miles per hour"}
ABBREVIATIONS = {"mr": ("mister",), "mrs": ("missus", "misses"), "ms": ("miz",), "dr": ("doctor",),
                 "st": ("saint", "street"), "prof": ("professor",), "rev": ("reverend",), "gen": ("general",),
                 "col": ("colonel",), "capt": ("captain",), "lt": ("lieutenant",), "sgt": ("sergeant",),
                 "jr": ("junior",), "sr": ("senior",), "messrs": ("messieurs",), "mme": ("madame",),
                 "mlle": ("mademoiselle",), "vs": ("versus",), "etc": ("etcetera",), "viz": ("namely",),
                 "gov": ("governor",)}
# Expanded only directly before a number.
NUMBERED = {"no": ("number",), "nos": ("numbers",), "vol": ("volume",), "ch": ("chapter",), "fig": ("figure",),
            "p": ("page",), "pp": ("pages",), "art": ("article",), "ca": ("circa",), "c": ("circa",),
            "r": ("reigned", "ruled"), "fl": ("flourished",), "b": ("born",), "d": ("died",)}
HEADINGS = {"chapter", "book", "part", "volume", "act", "scene", "section", "canto", "appendix", "article"}
SYMBOLS = {"&": ("and",), "%": ("percent",), "+": ("plus",), "=": ("equals",), "×": ("times", "by"),
           "°": ("degree", "degrees"), "@": ("at",)}
CONTRACTIONS = {"can't": "cannot", "won't": "willnot", "shan't": "shallnot", "let's": "letus", "'tis": "itis",
                "'twas": "itwas"}
ENDINGS = {"n't": ("not",), "'re": ("are",), "'ve": ("have",), "'ll": ("will", "shall"), "'d": ("had", "would"),
           "'m": ("am",), "'s": ("is", "has")}
# Words that sound the same in ordinary English speech. Number words are left out on purpose: "for" heard for
# "four" is reported, not excused.
HOMOPHONES = """
accept except|accepted excepted|accepting excepting|affect effect|affected effected|aisle isle|aloud allowed|altar alter|ascent assent|bare bear|baron barren|base bass|be bee|beach beech|bean been
berth birth|board bored|bough bow|brake break|bridal bridle|canvas canvass|capital capitol|cede seed
ceiling sealing|cell sell|cellar seller|cent scent sent|cereal serial|chord cord|cite sight site|cocks cox|coarse course
complement compliment|council counsel|councillor counsellor councilor counselor|creak creek|currant current
days daze|dear deer|dew due|die dye|died dyed|dying dyeing|draft draught|either ether|fair fare|feat feet|find fined|fir fur
flair flare|flea flee|flour flower|foul fowl|gait gate|genes jeans|grate great|groan grown|guessed guest
hail hale|hair hare|hall haul|hart heart|heal heel|hear here|heard herd|heir air|him hymn|hole whole|holy wholly
hour our|idle idol|key quay|knead need|knew new|knight night|knot not|know no|knows nose|lain lane|leased least
lead led|lessen lesson|loan lone|made maid|mail male|main mane|manner manor|marshal martial|maze maize|meat meet
medal meddle|mind mined|missed mist|moan mown|morning mourning|muscle mussel|naval navel|oar ore|pail pale
pain pane|pair pare pear|passed past|patience patients|pause paws|peace piece|peak peek|peal peel|pedal peddle
plain plane|pole poll|pray prey|principal principle|profit prophet|rain reign rein|raise rays|rap wrap|rapped rapt wrapped|read red
reed read|real reel|right rite write|rights rites writes|ring wring|road rode|roads rhodes|role roll|root route|rose rows|rye wry
sail sale|scene seen|sea see|seam seem|sew so sow|shear sheer|slay sleigh|soar sore|sole soul|some sum|son sun
staid stayed|stair stare|stake steak|stationary stationery|steal steel|storey story|straight strait|suite sweet
tail tale|taught taut|tea tee|tear tier|team teem|their there they're|threw through|throne thrown|tide tied|toe tow
vain vane vein|vale veil|waist waste|wait weight|waive wave|ware wear where|way weigh|weak week|weather whether
which witch|whose who's|will we'll|wood would|yoke yolk|your you're"""
SAME_SOUND = {}
for _group in re.split(r"[|\n]", HOMOPHONES.strip()):
    for _word in _group.split():
        SAME_SOUND.setdefault(_word, set()).add("~" + _group.split()[0])
VULGAR = {"¼": "1⁄4", "½": "1⁄2", "¾": "3⁄4", "⅓": "1⁄3", "⅔": "2⁄3", "⅛": "1⁄8", "⅜": "3⁄8", "⅝": "5⁄8",
          "⅞": "7⁄8", "⅕": "1⁄5", "⅖": "2⁄5", "⅗": "3⁄5", "⅘": "4⁄5", "⅙": "1⁄6", "⅚": "5⁄6"}
DENOMINATORS = {2: ("half", "halves"), 4: ("quarter", "quarters")}
NUMBER = r"\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?"
TOKEN = re.compile(
    r"(?P<fraction>\d+ \d{1,2}⁄\d{1,2}|\d{1,2}⁄\d{1,2}|(?<![\d/])\d{1,2}/\d{1,2}(?![\d/]))"
    r"|(?P<pair>(?<![\d:.,])\d{1,3}:\d{1,3}(?![\d:]))"
    r"|(?P<money>[$£€] ?(?:" + NUMBER + r"))"
    r"|(?P<number>" + NUMBER + r")(?P<suffix>(?:st|nd|rd|th|s)(?![^\W_]))?"
    r"|(?P<dotted>(?<![^\W_])(?:[^\W\d_]\.){2,}(?:[^\W\d_](?![^\W_]))?)"
    r"|(?P<word>'(?:tis|twas)(?![^\W_])|[^\W\d_]+(?:'[^\W\d_]+)*)"
    r"|(?P<symbol>[&%+=×°@])", re.IGNORECASE)


class Unit:
    """One spoken unit: its written text, the ways it can be said (letters only) and its kind.

    Forms that start with "~" (a group of homophones) or "^" (a recogniser's way of writing a reference) are
    compared only between single units."""
    __slots__ = ("text", "forms", "kind", "start", "end")

    def __init__(self, text, forms, kind, start, end):
        self.text, self.forms, self.kind, self.start, self.end = text, frozenset(forms), kind, start, end

    @property
    def silent(self):
        return "" in self.forms


def cardinal(value):
    """The words of a whole number, without "and"."""
    if value < 20:
        return [ONES[value]]
    if value < 100:
        return [TENS[value // 10], *([ONES[value % 10]] if value % 10 else [])]
    if value < 1000:
        return [ONES[value // 100], "hundred", *(cardinal(value % 100) if value % 100 else [])]
    name, size = next((name, size) for name, size in reversed(SCALES.items()) if value >= size)
    return [*cardinal(value // size), name, *(cardinal(value % size) if value % size else [])]


def readings(digits):
    """Every ordinary way to say a run of digits: as a quantity, and in pairs as for a year or a reference."""
    if len(digits) > 15:
        return [[ONES[int(d)] for d in digits]]
    value = int(digits)
    if len(digits) > 1 and digits[0] == "0":
        rest = digits.lstrip("0")
        tail, zeros = cardinal(int(rest)) if rest else [], len(digits) - len(rest)
        return [["oh"] * zeros + tail, ["zero"] * zeros + tail, cardinal(value)]
    found = [cardinal(value)]
    high, low = divmod(value, 100)
    if 100 <= value <= 9999 and low:
        found.append([*cardinal(high), *(["oh"] if low < 10 else []), *cardinal(low)])
    if 1000 <= value <= 9999 and high % 10:
        found.append([*cardinal(high), "hundred", *(cardinal(low) if low else [])])
    return found


def ordinal(words):
    last = words[-1]
    return [*words[:-1], IRREGULAR_ORDINALS.get(last) or (last[:-1] + "ieth" if last[-1] == "y" else last + "th")]


def plural(words):
    last = words[-1]
    return [*words[:-1], last[:-1] + "ies" if last[-1] == "y" else last + "es" if last[-1] == "x" else last + "s"]


ORDINAL_WORDS = {ordinal([word])[0] for word in CARDINAL_WORDS}


def number_forms(written, suffix=""):
    whole, _, decimals = written.replace(",", "").partition(".")
    found = readings(whole)
    if decimals:
        tails = [[ONES[int(d)] for d in decimals], ["oh" if d == "0" else ONES[int(d)] for d in decimals]]
        if decimals[0] != "0" and len(decimals) < 4:
            tails.append(cardinal(int(decimals)))
        found = [[*words, "point", *tail] for words in found for tail in tails]
        if whole == "0":
            found += [words[1:] for words in found]
    if suffix == "s":
        return [plural(words) for words in found]
    return [ordinal(words) for words in found] if suffix else found


def pair_forms(written):
    """A verse, a time or another "5:33". Recognisers also write it "5.33", which the "^" form stands for."""
    first, second = written.split(":")
    found = ["".join(a + b) for a in readings(first) for b in readings(second)]
    clock = {"".join(readings(first)[0]), "".join(readings(first)[0]) + "oclock"} if second == "00" else set()
    return {*found, *("^" + words for words in found), *clock,
            *("".join([*a, word, *b]) for a in readings(first) for b in readings(second) for word in ("verse", "verses"))}


def fraction_forms(written):
    whole, top, bottom = re.fullmatch(r"(?:(\d+) )?(\d+)[⁄/](\d+)", written).groups()
    top, bottom = int(top), int(bottom)
    if not bottom:
        return [[*cardinal(top), "over", "zero"]]
    by = ordinal(cardinal(bottom))
    one, many = DENOMINATORS.get(bottom) or ("".join(by), "".join(plural(by)))
    found = [[*cardinal(top), one if top == 1 else many], [*cardinal(top), "over", *cardinal(bottom)]]
    if bottom == 4:
        found.append([*cardinal(top), "fourth" if top == 1 else "fourths"])
    if top == 1:
        found += [["a", one], [one]]
    if whole is None:
        # A slash also writes a date or a pair of numbers ("24/7").
        return found + ([[*cardinal(top), *cardinal(bottom)]] if "/" in written else [])
    return [[*cardinal(int(whole)), "and", *part] for part in found]


def money_forms(written):
    one, many, cent, cents = CURRENCIES[written[0]]
    amount = written[1:].strip()
    found = [[*words, name] for words in number_forms(amount) for name in (many, one)]
    whole, _, small = amount.replace(",", "").partition(".")
    if len(small) == 2:
        head = [*cardinal(int(whole)), one if int(whole) == 1 else many] if int(whole) else []
        tail = cardinal(int(small)) if int(small) else []
        unit = [cent if int(small) == 1 else cents] if tail else []
        found += [[*head, *tail, *unit], [*head, *tail], [*head, *(["and"] if head and tail else []), *tail, *unit]]
    return [words for words in found if words]


def roman_value(text):
    if not text or not re.fullmatch(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})", text):
        return None
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    return sum(-values[c] if values[c] < values[n] else values[c] for c, n in zip(text, text[1:] + "I"))


SPELLINGS = [(re.compile(pattern), replacement) for pattern, replacement in (
    (r"aeroplane", "airplane"), (r"aluminium", "aluminum"), (r"connexion", "connection"),
    (r"(?<=[a-z]{2})is(e[drs]?|ing|ations?)$", r"iz\1"),
    (r"(?<=[a-z]{2})ys(e[drs]?|ing)$", r"yz\1"),
    (r"(?<=[a-z][b-df-hj-np-tv-z])our(?=(?:s|ed|ing|able|ably|ites?|less|ful|hood|ers?|y)?$)", "or"),
    (r"(?<=[a-z]{2}[bdgmtv])re(s?)$", r"er\1"),
    (r"(?<=[a-z][aeiou])ll(ed|ing|ers?|ors?|ous)$", r"l\1"),
    (r"(?<=[a-z]{2})ogue(s?)$", r"og\1"),
    (r"(?<=[a-z]{2})ence(s?)$", r"ense\1"),
    (r"(?<=[a-z]{3})mme(s?)$", r"m\1"),
    (r"(?<=[a-z]{2})dgement", "dgment"),
    (r"^(skil|wil|ful|fulfil|instal|enrol|enthral|distil|instil)l(?=[a-z])", r"\1"),
    (r"(?<=[a-z])[ao]e(?=[a-z])", "e"))]


@lru_cache(maxsize=1 << 16)
def orthography(word):
    """One spelling for British and American variants of a word."""
    if len(word) < 6:
        return {"grey": "gray", "tyre": "tire", "tyres": "tires", "metre": "meter", "litre": "liter",
                "fibre": "fiber"}.get(word, word)
    for pattern, replacement in SPELLINGS:
        word = pattern.sub(replacement, word)
    return word


def plain(text):
    """Text without diacritics or ligatures, with one kind of apostrophe and fractions kept as fractions."""
    text = re.sub("(?<=[0-9])([" + "".join(VULGAR) + "])", r" \1", text)
    text = re.sub("[’‘`´ʿʾ]", "'", "".join(VULGAR.get(c, c) for c in text))
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.replace("œ", "oe").replace("Œ", "Oe").replace("æ", "ae").replace("Æ", "Ae").replace("ß", "ss")


def word_forms(word):
    lowered = word.lower()
    bare = lowered.replace("'", "")
    found = {orthography(bare), *SAME_SOUND.get(lowered, SAME_SOUND.get(bare, ()) if lowered.endswith("'s") else ())}
    if lowered in CONTRACTIONS:
        return {*found, CONTRACTIONS[lowered]}
    for ending, expansions in ENDINGS.items():
        if lowered.endswith(ending) and len(lowered) > len(ending):
            found |= {lowered[:-len(ending)] + value for value in expansions}
    return found


def is_month(match):
    return match is not None and (match.group().lower() in MONTHS or match.group().lower() in MONTH_NAMES)


def number_unit(match, before, after, text):
    number, suffix = match.group("number"), (match.group("suffix") or "").lower()
    found = number_forms(number, suffix)
    if not suffix and number.isdigit() and 1 <= int(number) <= 31 and (is_month(before) or is_month(after)):
        # "3 June" may be said "the third of June"; "3" and "third" stay different everywhere else.
        day = ordinal(cardinal(int(number)))
        found += [day, ["the", *day], *([[*day, "of"], ["the", *day, "of"]] if is_month(after) else [])]
    start = match.start()
    if text[max(0, start - 1):start] in ("-", "−", "–") and (
            start == 1 or not (text[start - 2].isalnum() or text[start - 2] in ")-–—.,")):
        found = [[sign, *words] for words in found for sign in ("minus", "negative")]
    forms = {"".join(words) for words in found}
    if re.fullmatch(r"\d{1,3}\.\d{1,3}", number) and not suffix:
        forms |= {form for form in pair_forms(number.replace(".", ":")) if form.startswith("^")}
    return Unit(match.group(), forms, "number", start, match.end())


def word_unit(match, before, after, text):
    value, start, end = match.group(), match.start(), match.end()
    lowered, gap = value.lower(), text[before.end():start] if before is not None else ""
    if lowered in CARDINAL_WORDS or lowered in ORDINAL_WORDS:
        return Unit(value, {lowered}, "spelled", start, end)
    found, kind, period = word_forms(value), "word", text[end:end + 1] == "."
    found |= set(ABBREVIATIONS.get(lowered, ()))
    if lowered in MONTHS and value[0].isupper():
        found.add(MONTHS[lowered])
    if (lowered in NUMBERED and (period or lowered in ("ca", "fl")) and after is not None and after.group("number")
            and re.fullmatch(r"\.?\s*", text[end:after.start()])):
        found |= set(NUMBERED[lowered])
    if value == "M" and period and after is not None and after.group("word") and after.group()[0].isupper():
        found.add("monsieur")
    if lowered in UNITS and before is not None and before.group("number") and gap in ("", " "):
        name = UNITS[lowered]
        found |= {name.replace(" ", ""), PLURALS.get(name, name + "s").replace(" ", "")}
    roman = roman_value(value)
    if roman and before is not None and (before.group().lower() in HEADINGS and not gap.strip()
                                         or len(value) > 1 and before.group()[0].isupper() and gap == " "):
        words = cardinal(roman)
        found |= {"".join(words), "".join(ordinal(words)), "the" + "".join(ordinal(words))}
        kind = "number"
    return Unit(value, found, kind, start, end)


def tokens(text):
    """The spoken units of a text, in order."""
    text = plain(text)
    units, matches = [], list(TOKEN.finditer(text))
    for n, match in enumerate(matches):
        before = matches[n - 1] if n else None
        after = matches[n + 1] if n + 1 < len(matches) else None
        value, kind, start, end = match.group(), match.lastgroup, match.start(), match.end()
        if match.group("number") is not None:
            if before is not None and (before.group("number") or before.group("pair")):
                gap = text[before.end():start]
                if re.fullmatch(r"\s?[-–—−]\s?", gap):
                    units.append(Unit(gap.strip(), ("", "to", "until", "through"), "range", before.end(), start))
            units.append(number_unit(match, before, after, text))
        elif kind == "pair":
            units.append(Unit(value, pair_forms(value), "number", start, end))
        elif kind == "fraction":
            units.append(Unit(value, {"".join(words) for words in fraction_forms(value)}, "number", start, end))
        elif kind == "money":
            units.append(Unit(value, {"".join(words) for words in money_forms(value)}, "money", start, end))
        elif kind == "dotted":
            units.append(Unit(value, {value.replace(".", "").lower()}, "word", start, end))
        elif kind == "symbol":
            if value in "&%°" or after is not None and after.group("number"):
                units.append(Unit(value, SYMBOLS[value], "symbol", start, end))
        else:
            units.append(word_unit(match, before, after, text))
    return grouped(units, text)


def grouped(units, text):
    """Joins the words of one spoken number ("two hundred and forty thousand", "4 thousand") into one unit."""
    out, i = [], 0
    while i < len(units):
        unit, lowered = units[i], units[i].text.lower()
        article = lowered == "a" and i + 1 < len(units) and units[i + 1].text.lower() in ("hundred", *SCALES)
        if unit.kind not in ("spelled", "number", "money") and not article:
            out.append(unit)
            i += 1
            continue
        members, parts, j = [unit], [{"one"} if article else unit.forms], i + 1
        while j < len(units):
            word, last = units[j].text.lower(), members[-1].text.lower()
            if not re.fullmatch(r"\s+|-", text[members[-1].end:units[j].start]):
                break
            large = word == "hundred" or word in SCALES
            after_large = last in ("hundred", "and") or last in SCALES
            if word == "and" and last != "and" and after_large and j + 1 < len(units) and (
                    units[j + 1].kind in ("spelled", "number")):
                members.append(units[j])
            elif large or units[j].kind == "spelled" and members[-1].kind == "spelled" or (
                    after_large and units[j].kind in ("spelled", "number")):
                members.append(units[j])
                parts.append(units[j].forms)
            else:
                break
            j += 1
        if len(parts) == 1:
            out.append(Unit(unit.text, unit.forms, "number", unit.start, unit.end))
            i += 1
            continue
        if unit.kind == "money":
            names, scale = CURRENCIES[unit.text[0]], product([p for p in parts[1:]])
            forms = {"".join(words) + size + name for words in number_forms(unit.text[1:].strip())
                     for size in scale for name in (names[1], names[0])}
        else:
            forms = set(product(parts))
            value = spelled_value(["one" if m.text.lower() == "a" else m.text.lower() for m in members
                                   if m.text.lower() != "and"])
            if value is not None:
                forms |= {"".join(words) for words in readings(str(value))}
        out.append(Unit(text[unit.start:members[-1].end], forms, "number", unit.start, members[-1].end))
        i = j
    return out


def spelled_value(words):
    """The value of plain cardinal words ("nineteen hundred and five"), or None for anything else."""
    total = current = 0
    last = None
    for word in words:
        if word in ONES:
            small = ONES.index(word)
            if last == "one" or last == "ten" and not 0 < small < 10:
                return None
            current, last = current + small, "one"
        elif word in TENS[2:]:
            if last in ("one", "ten"):
                return None
            current, last = current + 10 * TENS.index(word), "ten"
        elif word == "hundred" and 0 < current < 100:
            current, last = current * 100, "hundred"
        elif word in SCALES and current:
            total, current, last = total + current * SCALES[word], 0, "scale"
        else:
            return None
    return total + current


def product(parts):
    """Every concatenation of one form from each part, or nothing if there are too many to compare."""
    found = {""}
    for forms in parts:
        found = {a + b for a in found for b in forms if b[:1] not in ("~", "^")}
        if len(found) > MAX_FORMS:
            return set()
    return found


def same(reference, heard):
    """Whether two runs of units share a spoken form. Runs too long to compare are never equivalent."""
    if len(reference) == len(heard) == 1 and not reference[0].forms.isdisjoint(heard[0].forms):
        return True
    if not reference or not heard or len(reference) > MAX_WINDOW or len(heard) > MAX_WINDOW:
        return False
    return not product([u.forms for u in reference]).isdisjoint(product([u.forms for u in heard]))


OUTLINES = [(re.compile(pattern), replacement) for pattern, replacement in (
    (r"^[kgp]n", "n"), (r"^wr", "r"), (r"ph", "f"), (r"sch|sh", "s"), (r"c(?=[eiy])", "s"), (r"ck|ch|qu|kh|gh", "k"),
    (r"dg", "j"), (r"th|d", "t"), (r"x", "ks"), (r"[cgqj]", "k"), (r"z", "s"), (r"v", "f"), (r"b", "p"),
    (r"[aeiouyhw]", ""), (r"(.)\1+", r"\1"))]


@lru_cache(maxsize=1 << 16)
def outline(word):
    """A rough consonant outline in which letters that stand for similar sounds are one symbol."""
    for pattern, replacement in OUTLINES:
        word = pattern.sub(replacement, word)
    return word


@lru_cache(maxsize=1 << 17)
def similarity(a, b):
    """0 to 1: how alike two words are, by letters and by consonant outline."""
    letters_alike = SequenceMatcher(None, a, b, autojunk=False).ratio()
    return (letters_alike + SequenceMatcher(None, outline(a), outline(b), autojunk=False).ratio()) / 2


@lru_cache(maxsize=1 << 17)
def rough(a, b):
    """A cheap likeness that only guides the alignment."""
    x, y = {a[i:i + 2] for i in range(len(a) - 1)} or {a}, {b[i:i + 2] for i in range(len(b) - 1)} or {b}
    return 2 * len(x & y) / (len(x) + len(y))


def letters(units):
    return "".join(re.sub(r"[^a-z0-9]", "", unit.text.lower()) for unit in units)


def align(reference, heard):
    """The cheapest pairing of two unit lists: (reference index or None, heard index or None), in order."""
    n, m = len(reference), len(heard)
    if n > MAX_UNITS or m > MAX_UNITS:
        raise ValueError("Transcript exceeds bounded word alignment")
    x, y = [letters([u]) for u in reference], [letters([u]) for u in heard]
    drop, add = [0.0 if u.silent else 1.0 for u in reference], [0.0 if u.silent else 1.0 for u in heard]
    table = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[""] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        table[i][0], back[i][0] = table[i - 1][0] + drop[i - 1], "drop"
    for j in range(1, m + 1):
        table[0][j], back[0][j] = table[0][j - 1] + add[j - 1], "add"
    for i in range(1, n + 1):
        forms = reference[i - 1].forms
        for j in range(1, m + 1):
            cost = 0.0 if not forms.isdisjoint(heard[j - 1].forms) else 1.9 - 1.2 * rough(x[i - 1], y[j - 1])
            table[i][j], back[i][j] = min((table[i - 1][j - 1] + cost, "pair"), (table[i - 1][j] + drop[i - 1], "drop"),
                                          (table[i][j - 1] + add[j - 1], "add"), key=lambda option: option[0])
    rows, i, j = [], n, m
    while i or j:
        step = back[i][j]
        i, j = i - (step != "add"), j - (step != "drop")
        rows.append((i if step != "add" else None, j if step != "drop" else None))
    return rows[::-1]


def common(word):
    """Whether a recogniser can be expected to know this word: ordinary English, not a name or a rare term."""
    word = word.lower().replace("'", "")
    return word in COMMON or orthography(word) in COMMON


def judge(expected, heard):
    """The kind of one expected unit heard as one other unit."""
    if expected.kind == "number" or heard.kind == "number":
        return "number"
    if similarity(letters([expected]), letters([heard])) < VARIANT_SIMILARITY:
        return "substitution"
    # A recogniser can spell an ordinary English word. If it writes something else, even something similar, either
    # another word was said ("west" for "east") or the word was garbled ("Hacidhi" for "city").
    return "substitution" if common(expected.text) else "variant"


def edit(kind, start, reference, heard):
    return {"kind": kind, "start": start, "end": start + len(reference), "words": max(len(reference), len(heard)),
            "expected": " ".join(u.text for u in reference), "heard": " ".join(u.text for u in heard)}


def picked(reference, heard, rows):
    return [reference[i] for i, _ in rows if i is not None], [heard[j] for _, j in rows if j is not None]


def resolve(reference, heard, rows, start):
    """The edits of one stretch in which the alignment found differences; `start` is its first reference index."""
    r, h = picked(reference, heard, rows)
    if same(r, h) or not any(not u.silent for u in r + h):
        return []
    # The largest equivalent stretch inside, for example a reformatted number beside a missing word.
    for width in range(len(rows) - 1, 1, -1):
        for a in range(len(rows) - width + 1):
            if same(*picked(reference, heard, rows[a:a + width])):
                middle = start + sum(i is not None for i, _ in rows[:a + width])
                return (resolve(reference, heard, rows[:a], start)
                        + resolve(reference, heard, rows[a + width:], middle))
    if (r and h and len(r) + len(h) > 2 and not any(u.kind == "number" for u in r + h)
            and any(not common(u.text) for u in r) and abs(len(letters(r)) - len(letters(h))) <= 2
            and similarity(letters(r), letters(h)) >= JOINED_SIMILARITY):
        # A name the recogniser split or joined is one variant, provided no word's worth of letters is lost.
        return [edit("variant", start, r, h)]
    edits, position = [], start
    for i, j in rows:
        x, y = [reference[i]] if i is not None else [], [heard[j]] if j is not None else []
        if x and y:
            if not same(x, y):
                edits.append(edit(judge(x[0], y[0]), position, x, y))
        elif not (x or y)[0].silent:
            edits.append(edit("missing" if x else "extra", position, x, y))
        position += len(x)
    return edits


def joined(edits):
    """Adjacent missing (or extra) units become one edit."""
    out = []
    for row in edits:
        last = out[-1] if out else None
        if last and last["kind"] == row["kind"] in ("missing", "extra") and last["end"] == row["start"]:
            last.update(end=row["end"], words=last["words"] + row["words"],
                        expected=(last["expected"] + " " + row["expected"]).strip(),
                        heard=(last["heard"] + " " + row["heard"]).strip())
        else:
            out.append(dict(row))
    return out


def stretches(rows, reference, heard):
    """Maximal runs of adjacent differences in an alignment, each with the reference index where it starts. A run
    that becomes equivalent together with one matching neighbour is no difference: "3 June" and "the third of
    June" align on the number and leave "the" and "of" over."""
    matched = [i is not None and j is not None and not reference[i].forms.isdisjoint(heard[j].forms) for i, j in rows]
    out, position, a = [], 0, 0
    while a < len(rows):
        if matched[a]:
            position, a = position + 1, a + 1
            continue
        b = a
        while b < len(rows) and not matched[b]:
            b += 1
        around = [(max(0, a - left), min(len(rows), b + right)) for left, right in ((1, 0), (0, 1), (1, 1), (1, 2))]
        if not any(same(*picked(reference, heard, rows[x:y])) for x, y in around):
            out.append((position, rows[a:b]))
        position += sum(i is not None for i, _ in rows[a:b])
        a = b
    return out


def repeats(body, row):
    """Whether extra words say again what stands directly before or after them."""
    added, at = tokens(row["heard"]), row["start"]
    n = len(added)
    return bool(n) and any(len(near) == n and same(near, added) for near in (body[max(0, at - n):at], body[at:at + n]))


def compare(expected, transcript, context=""):
    """Located edits between the text that should be spoken and what a recogniser heard.

    The transcript may begin with audio of `context`, whose differences are ignored. Positions count units from
    the start of `expected`; an edit is `opening` if it touches the first unit and `closing` if it touches or
    follows the last."""
    prefix, body = tokens(context) if context else [], tokens(expected)
    if all(u.silent for u in body):
        raise ValueError("Reference contains no scorable words")
    reference, heard, skip = prefix + body, tokens(transcript), len(prefix)
    found = []
    for start, rows in stretches(align(reference, heard), reference, heard):
        found += resolve(reference, heard, rows, start)
    edits = []
    for row in joined(found):
        if row["start"] < skip or skip and row["kind"] == "extra" and row["start"] == skip:
            # Inside the context, or words between context and piece that belong to neither side for certain.
            if row["end"] <= skip:
                continue
            row["expected"] = " ".join(u.text for u in body[:row["end"] - skip])
            row["start"] = skip
        row.update(start=row["start"] - skip, end=row["end"] - skip)
        row["repeat"] = row["kind"] == "extra" and repeats(body, row)
        row["where"] = "opening" if row["start"] == 0 else "closing" if row["end"] >= len(body) else "interior"
        edits.append(row)
    return {"normalization": NAME, "reference_units": len(body), "heard_units": len(heard), "edits": edits}
