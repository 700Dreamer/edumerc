"""
School words in Swahili and Luganda, and a few English ones, with what to search for instead.
The language model knows little Luganda, so these do that part. Add words freely; no other
change is needed. Spellings are lower case; a word also matches when it is longer at the end.
"""
import re

ENGLISH = {
    'uniform': 'uniform shirt', 'uniforms': 'uniform shirt', 'tutor': 'coach teacher', 'tuition': 'coach lessons',
    'maths': 'mathematics', 'math': 'mathematics', 'bursary': 'scholarship', 'bursaries': 'scholarship',
    'fees': 'scholarship',
}
SWAHILI = {
    'shule': 'school', 'sare': 'uniform shirt', 'kitabu': 'book', 'vitabu': 'book', 'kalamu': 'pen', 'penseli': 'pencil',
    'daftari': 'exercise book', 'madaftari': 'exercise book', 'mwalimu': 'teacher coach', 'walimu': 'teacher coach',
    'mwanafunzi': 'student', 'wanafunzi': 'student', 'hisabati': 'mathematics', 'sayansi': 'science',
    'kiingereza': 'english', 'fizikia': 'physics', 'kemia': 'chemistry', 'biolojia': 'biology',
    'mtihani': 'exam', 'mitihani': 'exam', 'ada': 'school fees scholarship', 'karo': 'school fees scholarship', 'msaada': 'help',
    'ufadhili': 'scholarship', 'mchango': 'donation', 'bweni': 'boarding', 'wasichana': 'girls', 'wavulana': 'boys',
    'klabu': 'club', 'vilabu': 'club', 'somo': 'lesson', 'masomo': 'lesson', 'begi': 'bag', 'mkoba': 'bag',
    'shati': 'shirt', 'viatu': 'shoes', 'kompyuta': 'computer', 'muziki': 'music', 'habari': 'news',
    'mnada': 'auction', 'samani': 'furniture', 'dawati': 'desk', 'madawati': 'desk', 'msingi': 'primary', 'sekondari': 'secondary',
}
LUGANDA = {
    'ssomero': 'school', 'essomero': 'school', 'masomero': 'school', 'amasomero': 'school', 'yunifoomu': 'uniform shirt',
    'yunifomu': 'uniform shirt', 'kitabo': 'book', 'ekitabo': 'book', 'bitabo': 'book', 'ebitabo': 'book',
    'kkalaamu': 'pen', 'ekkalaamu': 'pen', 'musomesa': 'teacher coach', 'omusomesa': 'teacher coach',
    'basomesa': 'teacher coach', 'abasomesa': 'teacher coach', 'muyizi': 'student', 'omuyizi': 'student',
    'bayizi': 'student', 'abayizi': 'student', 'kubala': 'mathematics', 'okubala': 'mathematics', 'ssaayansi': 'science',
    'lungereza': 'english', 'olungereza': 'english', 'luganda': 'luganda', 'oluganda': 'luganda',
    'kigezo': 'exam', 'ekigezo': 'exam', 'bigezo': 'exam', 'ebigezo': 'exam', 'bisale': 'school fees scholarship', 'ebisale': 'school fees scholarship',
    'buyambi': 'help', 'obuyambi': 'help', 'sikaala': 'scholarship', 'bawala': 'girls', 'abawala': 'girls',
    'balenzi': 'boys', 'abalenzi': 'boys', 'kiraabu': 'club', 'essomo': 'lesson', 'amasomo': 'lesson',
    'nsawo': 'bag', 'ensawo': 'bag', 'ssaati': 'shirt', 'essaati': 'shirt', 'ngatto': 'shoes', 'engatto': 'shoes',
    'kompyuta': 'computer', 'nnyimba': 'music', 'ennyimba': 'music', 'mawulire': 'news', 'amawulire': 'news',
    'ntebe': 'chair furniture', 'entebe': 'chair furniture', 'mmeeza': 'desk', 'emmeeza': 'desk',
}
# Small joining words that say nothing about what is wanted
FILLER = set(
    'a an the of for to in on at and or with my me i we our is are do does how what where which some any '
    'ya za la wa cha vya kwa na ni katika yangu '
    'lya bya ga gwa ka ku mu ne w y ey ez by eky eby ebya eya ow okuva'.split()
)
WORDS = {**ENGLISH, **SWAHILI, **LUGANDA}


def split(text):
    """Lower-case words; "P.7" and "p7" are the same word."""
    return re.findall(r'[^\W_]+', str(text or '').lower().replace('.', '').replace("'", ' ').replace('’', ' '))


def choices(text):
    """For each word that matters, the words that would do: [['okubala', 'mathematics'], ['p5']]."""
    words = split(text)
    kept = [word for word in words if word not in FILLER] or words
    return [list(dict.fromkeys([word, *WORDS.get(word, '').split()])) for word in kept]


def in_english(text):
    """The search as the language model should read it. Plain English is left as it was typed."""
    words = split(text)
    if not any(word in SWAHILI or word in LUGANDA for word in words):
        return ' '.join([str(text).strip(), *(ENGLISH[word] for word in words if word in ENGLISH)])
    return ' '.join(WORDS.get(word, word) for word in words if word not in FILLER)
