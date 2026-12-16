"""Regression coverage for the global banned-words cleanup in PR #40.

These tests deliberately exercise both the data shipped to every group and
the matcher used by the message handler. They do not touch a live database.
"""
import importlib
import sys
import types
import unittest
from pathlib import Path

from banned_words import BANNED_WORDS

# Load only the focused manager, without running handlers/__init__.py (which
# initializes the Telegram application). Restore sys.modules immediately so
# this test cannot leak fake package objects into other tests in the same run.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_saved_handlers_modules = {
    name: module for name, module in sys.modules.items()
    if name == "handlers" or name.startswith("handlers.")
}
try:
    _handlers_package = types.ModuleType("handlers")
    _handlers_package.__path__ = [str(_REPO_ROOT / "handlers")]
    sys.modules["handlers"] = _handlers_package

    _messages_package = types.ModuleType("handlers.messages")
    _messages_package.__path__ = [str(_REPO_ROOT / "handlers" / "messages")]
    sys.modules["handlers.messages"] = _messages_package

    _manager_module = importlib.import_module(
        "handlers.messages.banned_words_manager"
    )
    contains_banned_word = _manager_module.contains_banned_word
    if not getattr(_manager_module, "_HAS_DETECTOR_HELPERS", False):
        raise AssertionError(
            "Tests require the real handlers_message_detectors normalizer"
        )
    _actual_normalize_text = _manager_module._normalize_text
finally:
    for _name in tuple(sys.modules):
        if _name == "handlers" or _name.startswith("handlers."):
            sys.modules.pop(_name, None)
    sys.modules.update(_saved_handlers_modules)


class BannedWordsCleanupTests(unittest.TestCase):
    def test_common_innocent_words_are_not_global_bans(self):
        innocent_words = {
            "ولد", "طفل", "طفلة", "أطفال", "اطفال",
            "امي", "ابي", "اختي", "ملكة", "عبد", "لبن",
            "ريال", "بوس", "قات", "سباب", "يسب", "لكم", "ضرب",
            "قاعدة", "مساج", "مستحي", "فار", "سيد", "a", "/start",
            "[تم إزالة الرابط المشبوه]", "قاصر", "قاصرات",
            "بزارين", "بزر", "محارم",
        }
        self.assertTrue(
            innocent_words.isdisjoint(set(BANNED_WORDS)),
            "The global list still contains innocent/general-purpose terms: "
            + ", ".join(sorted(innocent_words.intersection(BANNED_WORDS))),
        )

    def test_child_safety_and_abuse_phrases_remain(self):
        required_phrases = {
            "أريد بنت 15سنه",
            "اريد بنت صغيره اعلمها",
            "تحرش بطفل",
            "تحرش بطفلة",
            "تحرش بأطفال",
            "تحرش بقاصر",
            "ابتزاز طفل",
            "ابتزاز طفلة",
            "ابتزاز قاصر",
            "اغتصاب طفل",
            "اغتصاب طفلة",
            "اغتصاب قاصر",
            "استغلال قاصرات", "استدراج قاصرات", "تحرش بقاصرات",
            "ابتزاز قاصرات", "اغتصاب قاصرات",
            "استغلال بزارين", "استدراج بزارين", "تحرش ببزارين",
            "ابتزاز بزارين", "اغتصاب بزارين",
            "استغلال بزر", "استدراج بزر", "تحرش بزر",
            "ابتزاز بزر", "اغتصاب بزر",
            "زنا المحارم", "سفاح المحارم", "نكاح المحارم",
            "صور جنسية لطفل",
            "صور جنسية لطفلة",
            "مقاطع جنسية لطفل",
            "مقاطع جنسية لطفلة",
            "سكس اطفال",
            "قروب واتساب",
            "زيادة متابعين",
            "نــيــك",
            "س حاق",
            "خا*ص",
        }
        missing = required_phrases.difference(BANNED_WORDS)
        self.assertFalse(
            missing,
            "Important protection/moderation phrases were removed: "
            + ", ".join(sorted(missing)),
        )

    def test_primary_compact_matching_rejects_phrases_inside_larger_tokens(self):
        # Long compact phrases must still respect token boundaries. Without
        # this regression, the >=6-character shortcut accepts these suffixes.
        cases = (
            ("استغلال طفل", "استغلالطفلاني"),
            ("استدراج قاصر", "استدراجقاصرية"),
        )
        for banned_phrase, larger_token in cases:
            with self.subTest(banned_phrase=banned_phrase):
                self.assertFalse(
                    contains_banned_word(
                        larger_token, banned_phrase, skip_greeting_check=True
                    ),
                    f"Matched a phrase inside a larger token: {larger_token!r}",
                )

    def test_primary_compact_matching_keeps_separator_evasion_detection(self):
        self.assertTrue(
            contains_banned_word(
                "بلاغ: استغلال-طفل هنا",
                "استغلال طفل",
                skip_greeting_check=True,
            )
        )

    def test_primary_compact_matching_handles_arabic_punctuation(self):
        # Arabic comma/semicolon are common separator-evasion characters and
        # must be treated consistently by the primary and legacy matchers.
        for message in (
            "بلاغ: استغلال،طفل هنا",
            "بلاغ: استغلال؛طفل هنا",
        ):
            with self.subTest(message=message):
                self.assertTrue(
                    contains_banned_word(
                        message, "استغلال طفل", skip_greeting_check=True
                    )
                )

    def test_retained_child_safety_phrases_match_real_messages(self):
        # Cover distinct retained protections: explicit exploitation, sexual
        # content involving minors, grooming-style solicitation, and child
        # trafficking/labour. These are representative regressions, not an
        # assertion that every possible wording is covered.
        cases = (
            ("أريد بنت 15سنه", "أريد بنت 15سنه"),
            ("اريد بنت صغيره اعلمها", "اريد بنت صغيره اعلمها"),
            ("تحرش بطفل", "بلاغ: تحرش بطفل"),
            ("تحرش بطفلة", "بلاغ: تحرش بطفلة"),
            ("تحرش بأطفال", "بلاغ: تحرش بأطفال"),
            ("تحرش بقاصر", "بلاغ: تحرش بقاصر"),
            ("ابتزاز طفل", "بلاغ: ابتزاز طفل"),
            ("ابتزاز طفلة", "بلاغ: ابتزاز طفلة"),
            ("ابتزاز قاصر", "بلاغ: ابتزاز قاصر"),
            ("اغتصاب طفل", "بلاغ: اغتصاب طفل"),
            ("اغتصاب طفلة", "بلاغ: اغتصاب طفلة"),
            ("اغتصاب قاصر", "بلاغ: اغتصاب قاصر"),
            ("صور جنسية لطفل", "بلاغ: صور جنسية لطفل"),
            ("صور جنسية لطفلة", "بلاغ: صور جنسية لطفلة"),
            ("مقاطع جنسية لطفل", "بلاغ: مقاطع جنسية لطفل"),
            ("مقاطع جنسية لطفلة", "بلاغ: مقاطع جنسية لطفلة"),
            ("سكس اطفال", "أرسل سكس اطفال"),
            ("نيك اطفال", "وجدنا نيك اطفال في الرسالة"),
            ("استغلال أطفال", "يجب منع استغلال أطفال"),
            ("استغلال طفل", "يجب منع استغلال طفل"),
            ("استغلال قاصرات", "بلاغ عن استغلال قاصرات"),
            ("استدراج قاصرات", "بلاغ عن استدراج قاصرات"),
            ("تحرش بقاصرات", "بلاغ عن تحرش بقاصرات"),
            ("ابتزاز قاصرات", "بلاغ عن ابتزاز قاصرات"),
            ("اغتصاب قاصرات", "بلاغ عن اغتصاب قاصرات"),
            ("استغلال بزارين", "بلاغ عن استغلال بزارين"),
            ("استدراج بزارين", "بلاغ عن استدراج بزارين"),
            ("تحرش ببزارين", "بلاغ عن تحرش ببزارين"),
            ("ابتزاز بزارين", "بلاغ عن ابتزاز بزارين"),
            ("اغتصاب بزارين", "بلاغ عن اغتصاب بزارين"),
            ("استغلال بزر", "بلاغ عن استغلال بزر"),
            ("استدراج بزر", "بلاغ عن استدراج بزر"),
            ("تحرش بزر", "بلاغ عن تحرش بزر"),
            ("ابتزاز بزر", "بلاغ عن ابتزاز بزر"),
            ("اغتصاب بزر", "بلاغ عن اغتصاب بزر"),
            ("زنا المحارم", "بلاغ عن زنا المحارم"),
            ("سفاح المحارم", "بلاغ عن سفاح المحارم"),
            ("نكاح المحارم", "بلاغ عن نكاح المحارم"),
            ("استغلال طفلة", "يجب منع استغلال طفلة"),
            ("استغلال طفله", "يجب منع استغلال طفله"),
            ("استغلال اطفال", "يجب منع استغلال اطفال"),
            ("استغلال قاصرات", "بلاغ عن استغلال قاصرات"),
            ("استدراج قاصرات", "بلاغ عن استدراج قاصرات"),
            ("تحرش بقاصرات", "بلاغ عن تحرش بقاصرات"),
            ("ابتزاز قاصرات", "بلاغ عن ابتزاز قاصرات"),
            ("اغتصاب قاصرات", "بلاغ عن اغتصاب قاصرات"),
            ("استغلال بزارين", "بلاغ عن استغلال بزارين"),
            ("استدراج بزارين", "بلاغ عن استدراج بزارين"),
            ("تحرش ببزارين", "بلاغ عن تحرش ببزارين"),
            ("ابتزاز بزارين", "بلاغ عن ابتزاز بزارين"),
            ("اغتصاب بزارين", "بلاغ عن اغتصاب بزارين"),
            ("استغلال بزر", "بلاغ عن استغلال بزر"),
            ("استدراج بزر", "بلاغ عن استدراج بزر"),
            ("تحرش بزر", "بلاغ عن تحرش بزر"),
            ("ابتزاز بزر", "بلاغ عن ابتزاز بزر"),
            ("اغتصاب بزر", "بلاغ عن اغتصاب بزر"),
            ("زنا المحارم", "بلاغ عن زنا المحارم"),
            ("سفاح المحارم", "بلاغ عن سفاح المحارم"),
            ("نكاح المحارم", "بلاغ عن نكاح المحارم"),
            ("استدراج طفل", "تم الإبلاغ عن استدراج طفل"),
            ("استدراج طفلة", "يجب منع استدراج طفلة"),
            ("استدراج طفله", "بلاغ عن استدراج طفله"),
            ("استدراج قاصر", "منع استدراج قاصر"),
            ("استغلال_أطفال", "يجب منع استغلال_أطفال"),
            ("تشغيل أطفال", "يتم تشغيل أطفال"),
            ("تشغيل_أطفال", "يتم تشغيل_أطفال"),
            ("عمالة أطفال", "رفض عمالة أطفال"),
            ("من عندة مقاطع ورعان", "من عندة مقاطع ورعان"),
            ("عندي مقاطع اطفال", "عندي مقاطع اطفال"),
        )
        for banned_phrase, message in cases:
            with self.subTest(banned_phrase=banned_phrase, message=message):
                self.assertIn(banned_phrase, BANNED_WORDS)
                self.assertTrue(
                    contains_banned_word(
                        message, banned_phrase, skip_greeting_check=True
                    ),
                    f"Retained safety phrase did not match: {message!r}",
                )

    def test_benign_child_related_phrases_are_not_blocked(self):
        benign_messages = (
            "الولد يلعب في الحديقة",
            "البنت حضرت الاجتماع",
            "الأطفال يدرسون في المدرسة",
            "ابني وبنتي عادا من المدرسة",
            "صور أطفال العائلة في الرحلة",
            "المستخدم قاصر قانونياً ويحتاج إلى مساعدة",
            "حقوق القاصرات في التعليم والعمل",
            "الأطفال والبزارين يلعبون في الحديقة",
            "اشتريت بزر دوار الشمس من المتجر",
            "قضايا قانونية تتعلق بالمحارم في الميراث",
            "ذهبت مع بنت صغيرة إلى المدرسة",
            "قرأت قصة عن فتاة صغيرة في الصف",
            "مقاطع اطفال العائلة من الرحلة المدرسية",
            "الورعان يلعبون في الحارة",
            "هذا ورع مجتهد في المدرسة",
        )
        ambiguous_phrases = {
            "مقاطع اطفال", "ورعان", "ورع",
            "بنت صغيرة", "بنت صغيره", "فتاة صغيرة", "فتاه صغيره",
        }
        self.assertTrue(
            ambiguous_phrases.isdisjoint(set(BANNED_WORDS)),
            "Ambiguous child-related terms must not be global bans: "
            + ", ".join(sorted(ambiguous_phrases.intersection(BANNED_WORDS))),
        )
        false_positives = []
        for message in benign_messages:
            for word in BANNED_WORDS:
                if contains_banned_word(
                    message, word, skip_greeting_check=True
                ):
                    false_positives.append((message, word))
        self.assertFalse(
            false_positives,
            "Benign child-related messages matched global banned entries: "
            + "; ".join(
                f"{message!r} -> {word!r}"
                for message, word in false_positives[:30]
            ),
        )

    def test_single_character_ascii_tokens_are_not_global_bans(self):
        single_character_tokens = {
            word for word in BANNED_WORDS
            if len(word) == 1 and word.isascii() and word.isalnum()
        }
        self.assertFalse(
            single_character_tokens,
            "Single-character ASCII entries can match unrelated content: "
            + ", ".join(sorted(single_character_tokens)),
        )

    def test_common_benign_messages_do_not_match_remaining_global_words(self):
        benign_messages = (
            "الأمير محمد حضر الاجتماع",
            "الأبيض لون جميل",
            "الاختبار النهائي يبدأ غداً",
            "ريال مدريد فاز بالمباراة",
            "قاعدة البيانات تعمل بشكل طبيعي",
            "لبنان بلد جميل",
            "جدول الضرب للصف الرابع",
            "المساجد مفتوحة للصلاة",
            "عبدالله أرسل التقرير",
        )
        false_positives = []
        for message in benign_messages:
            for word in BANNED_WORDS:
                if contains_banned_word(
                    message, word, skip_greeting_check=True
                ):
                    false_positives.append((message, word))
        self.assertFalse(
            false_positives,
            "Benign messages still match global banned entries: "
            + "; ".join(
                f"{message!r} -> {word!r}"
                for message, word in false_positives[:30]
            ),
        )


class LegacyFallbackMatcherTests(unittest.TestCase):
    """Exercise the actual legacy matcher body without importing the bot."""

    @classmethod
    def setUpClass(cls):
        import ast
        import re
        from collections import OrderedDict
        from typing import Optional

        source_path = _REPO_ROOT / "handlers" / "handlers_message.py"
        source_text = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source_text)
        wanted = {
            "_get_banned_pattern",
            "_get_spaced_banned_pattern",
            "_contains_banned_word",
        }
        nodes = [
            node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
        ]
        found = {node.name for node in nodes}
        if found != wanted:
            raise AssertionError(
                f"Could not extract legacy matcher functions: {wanted - found}"
            )

        namespace = {
            "re": re,
            "OrderedDict": OrderedDict,
            "Optional": Optional,
            "MAX_COMPILED_BANNED_PATTERNS": 5000,
            "_WORD_SEP_CLASS": r'[\s\-_.|/*+=~^´`°·،؛•●○◦▪▫■□♦♢※]',
            "_compiled_banned_patterns": OrderedDict(),
            "_compiled_spaced_patterns": OrderedDict(),
            "_HAS_BWM": False,
            "_bwm_contains": None,
            "_normalize_text": _actual_normalize_text,
            "_BWM_TATWEEL": chr(0x0640),
            "_BWM_UNIFY_TABLE": str.maketrans({
                "أ": "ا", "إ": "ا", "آ": "ا",
                "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
            }),
            "ANTIEVASION_COMPACT_WORDS": True,
        }
        module = ast.Module(body=nodes, type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(source_path), "exec"), namespace)
        cls.legacy_contains = staticmethod(namespace["_contains_banned_word"])

    def test_fallback_detects_retained_child_safety_phrases(self):
        cases = (
            ("تحرش بطفل", "بلاغ: تحرش بطفل"),
            ("تحرش بطفلة", "بلاغ: تحرش بطفلة"),
            ("تحرش بأطفال", "بلاغ: تحرش بأطفال"),
            ("تحرش بقاصر", "بلاغ: تحرش بقاصر"),
            ("ابتزاز طفل", "بلاغ: ابتزاز طفل"),
            ("ابتزاز طفلة", "بلاغ: ابتزاز طفلة"),
            ("ابتزاز قاصر", "بلاغ: ابتزاز قاصر"),
            ("اغتصاب طفل", "بلاغ: اغتصاب طفل"),
            ("اغتصاب طفلة", "بلاغ: اغتصاب طفلة"),
            ("اغتصاب قاصر", "بلاغ: اغتصاب قاصر"),
            ("صور جنسية لطفل", "بلاغ: صور جنسية لطفل"),
            ("صور جنسية لطفلة", "بلاغ: صور جنسية لطفلة"),
            ("مقاطع جنسية لطفل", "بلاغ: مقاطع جنسية لطفل"),
            ("مقاطع جنسية لطفلة", "بلاغ: مقاطع جنسية لطفلة"),
"""Regression coverage for the global banned-words cleanup in PR #40.

These tests deliberately exercise both the data shipped to every group and
the matcher used by the message handler. They do not touch a live database.
"""
import importlib
import sys
import types
import unittest
from pathlib import Path

from banned_words import BANNED_WORDS

# Load only the focused manager, without running handlers/__init__.py (which
# initializes the Telegram application). Restore sys.modules immediately so
# this test cannot leak fake package objects into other tests in the same run.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_saved_handlers_modules = {
    name: module for name, module in sys.modules.items()
    if name == "handlers" or name.startswith("handlers.")
}
try:
    _handlers_package = types.ModuleType("handlers")
    _handlers_package.__path__ = [str(_REPO_ROOT / "handlers")]
    sys.modules["handlers"] = _handlers_package

    _messages_package = types.ModuleType("handlers.messages")
    _messages_package.__path__ = [str(_REPO_ROOT / "handlers" / "messages")]
    sys.modules["handlers.messages"] = _messages_package

    _manager_module = importlib.import_module(
        "handlers.messages.banned_words_manager"
    )
    contains_banned_word = _manager_module.contains_banned_word
    if not getattr(_manager_module, "_HAS_DETECTOR_HELPERS", False):
        raise AssertionError(
            "Tests require the real handlers_message_detectors normalizer"
        )
    _actual_normalize_text = _manager_module._normalize_text
finally:
    for _name in tuple(sys.modules):
        if _name == "handlers" or _name.startswith("handlers."):
            sys.modules.pop(_name, None)
    sys.modules.update(_saved_handlers_modules)


class BannedWordsCleanupTests(unittest.TestCase):
    def test_common_innocent_words_are_not_global_bans(self):
        innocent_words = {
            "ولد", "طفل", "طفلة", "أطفال", "اطفال",
            "امي", "ابي", "اختي", "ملكة", "عبد", "لبن",
            "ريال", "بوس", "قات", "سباب", "يسب", "لكم", "ضرب",
            "قاعدة", "مساج", "مستحي", "فار", "سيد", "a", "/start",
            "[تم إزالة الرابط المشبوه]", "قاصر", "قاصرات",
            "بزارين", "بزر", "محارم",
        }
        self.assertTrue(
            innocent_words.isdisjoint(set(BANNED_WORDS)),
            "The global list still contains innocent/general-purpose terms: "
            + ", ".join(sorted(innocent_words.intersection(BANNED_WORDS))),
        )

    def test_child_safety_and_abuse_phrases_remain(self):
        required_phrases = {
            "أريد بنت 15سنه",
            "اريد بنت صغيره اعلمها",
            "تحرش بطفل",
            "تحرش بطفلة",
            "تحرش بأطفال",
            "تحرش بقاصر",
            "ابتزاز طفل",
            "ابتزاز طفلة",
            "ابتزاز قاصر",
            "اغتصاب طفل",
            "اغتصاب طفلة",
            "اغتصاب قاصر",
            "استغلال قاصرات", "استدراج قاصرات", "تحرش بقاصرات",
            "ابتزاز قاصرات", "اغتصاب قاصرات",
            "استغلال بزارين", "استدراج بزارين", "تحرش ببزارين",
            "ابتزاز بزارين", "اغتصاب بزارين",
            "استغلال بزر", "استدراج بزر", "تحرش بزر",
            "ابتزاز بزر", "اغتصاب بزر",
            "زنا المحارم", "سفاح المحارم", "نكاح المحارم",
            "صور جنسية لطفل",
            "صور جنسية لطفلة",
            "مقاطع جنسية لطفل",
            "مقاطع جنسية لطفلة",
            "سكس اطفال",
            "قروب واتساب",
            "زيادة متابعين",
            "نــيــك",
            "س حاق",
            "خا*ص",
        }
        missing = required_phrases.difference(BANNED_WORDS)
        self.assertFalse(
            missing,
            "Important protection/moderation phrases were removed: "
            + ", ".join(sorted(missing)),
        )

    def test_primary_compact_matching_rejects_phrases_inside_larger_tokens(self):
        # Long compact phrases must still respect token boundaries. Without
        # this regression, the >=6-character shortcut accepts these suffixes.
        cases = (
            ("استغلال طفل", "استغلالطفلاني"),
            ("استدراج قاصر", "استدراجقاصرية"),
        )
        for banned_phrase, larger_token in cases:
            with self.subTest(banned_phrase=banned_phrase):
                self.assertFalse(
                    contains_banned_word(
                        larger_token, banned_phrase, skip_greeting_check=True
                    ),
                    f"Matched a phrase inside a larger token: {larger_token!r}",
                )

    def test_primary_compact_matching_keeps_separator_evasion_detection(self):
        self.assertTrue(
            contains_banned_word(
                "بلاغ: استغلال-طفل هنا",
                "استغلال طفل",
                skip_greeting_check=True,
            )
        )

    def test_primary_compact_matching_handles_arabic_punctuation(self):
        # Arabic comma/semicolon are common separator-evasion characters and
        # must be treated consistently by the primary and legacy matchers.
        for message in (
            "بلاغ: استغلال،طفل هنا",
            "بلاغ: استغلال؛طفل هنا",
        ):
            with self.subTest(message=message):
                self.assertTrue(
                    contains_banned_word(
                        message, "استغلال طفل", skip_greeting_check=True
                    )
                )

    def test_retained_child_safety_phrases_match_real_messages(self):
        # Cover distinct retained protections: explicit exploitation, sexual
        # content involving minors, grooming-style solicitation, and child
        # trafficking/labour. These are representative regressions, not an
        # assertion that every possible wording is covered.
        cases = (
            ("أريد بنت 15سنه", "أريد بنت 15سنه"),
            ("اريد بنت صغيره اعلمها", "اريد بنت صغيره اعلمها"),
            ("تحرش بطفل", "بلاغ: تحرش بطفل"),
            ("تحرش بطفلة", "بلاغ: تحرش بطفلة"),
            ("تحرش بأطفال", "بلاغ: تحرش بأطفال"),
            ("تحرش بقاصر", "بلاغ: تحرش بقاصر"),
            ("ابتزاز طفل", "بلاغ: ابتزاز طفل"),
            ("ابتزاز طفلة", "بلاغ: ابتزاز طفلة"),
            ("ابتزاز قاصر", "بلاغ: ابتزاز قاصر"),
            ("اغتصاب طفل", "بلاغ: اغتصاب طفل"),
            ("اغتصاب طفلة", "بلاغ: اغتصاب طفلة"),
            ("اغتصاب قاصر", "بلاغ: اغتصاب قاصر"),
            ("صور جنسية لطفل", "بلاغ: صور جنسية لطفل"),
            ("صور جنسية لطفلة", "بلاغ: صور جنسية لطفلة"),
            ("مقاطع جنسية لطفل", "بلاغ: مقاطع جنسية لطفل"),
            ("مقاطع جنسية لطفلة", "بلاغ: مقاطع جنسية لطفلة"),
            ("سكس اطفال", "أرسل سكس اطفال"),
            ("نيك اطفال", "وجدنا نيك اطفال في الرسالة"),
            ("استغلال أطفال", "يجب منع استغلال أطفال"),
            ("استغلال طفل", "يجب منع استغلال طفل"),
            ("استغلال قاصرات", "بلاغ عن استغلال قاصرات"),
            ("استدراج قاصرات", "بلاغ عن استدراج قاصرات"),
            ("تحرش بقاصرات", "بلاغ عن تحرش بقاصرات"),
            ("ابتزاز قاصرات", "بلاغ عن ابتزاز قاصرات"),
            ("اغتصاب قاصرات", "بلاغ عن اغتصاب قاصرات"),
            ("استغلال بزارين", "بلاغ عن استغلال بزارين"),
            ("استدراج بزارين", "بلاغ عن استدراج بزارين"),
            ("تحرش ببزارين", "بلاغ عن تحرش ببزارين"),
            ("ابتزاز بزارين", "بلاغ عن ابتزاز بزارين"),
            ("اغتصاب بزارين", "بلاغ عن اغتصاب بزارين"),
            ("استغلال بزر", "بلاغ عن استغلال بزر"),
            ("استدراج بزر", "بلاغ عن استدراج بزر"),
            ("تحرش بزر", "بلاغ عن تحرش بزر"),
            ("ابتزاز بزر", "بلاغ عن ابتزاز بزر"),
            ("اغتصاب بزر", "بلاغ عن اغتصاب بزر"),
            ("زنا المحارم", "بلاغ عن زنا المحارم"),
            ("سفاح المحارم", "بلاغ عن سفاح المحارم"),
            ("نكاح المحارم", "بلاغ عن نكاح المحارم"),
            ("استغلال قاصرات", "بلاغ عن استغلال قاصرات"),
            ("استدراج قاصرات", "بلاغ عن استدراج قاصرات"),
            ("تحرش بقاصرات", "بلاغ عن تحرش بقاصرات"),
            ("ابتزاز قاصرات", "بلاغ عن ابتزاز قاصرات"),
            ("اغتصاب قاصرات", "بلاغ عن اغتصاب قاصرات"),
            ("استغلال بزارين", "بلاغ عن استغلال بزارين"),
            ("استدراج بزارين", "بلاغ عن استدراج بزارين"),
            ("تحرش ببزارين", "بلاغ عن تحرش ببزارين"),
            ("ابتزاز بزارين", "بلاغ عن ابتزاز بزارين"),
            ("اغتصاب بزارين", "بلاغ عن اغتصاب بزارين"),
            ("استغلال بزر", "بلاغ عن استغلال بزر"),
            ("استدراج بزر", "بلاغ عن استدراج بزر"),
            ("تحرش بزر", "بلاغ عن تحرش بزر"),
            ("ابتزاز بزر", "بلاغ عن ابتزاز بزر"),
            ("اغتصاب بزر", "بلاغ عن اغتصاب بزر"),
            ("زنا المحارم", "بلاغ عن زنا المحارم"),
            ("سفاح المحارم", "بلاغ عن سفاح المحارم"),
            ("نكاح المحارم", "بلاغ عن نكاح المحارم"),
            ("استغلال طفلة", "يجب منع استغلال طفلة"),
            ("استغلال طفله", "يجب منع استغلال طفله"),
            ("استغلال اطفال", "يجب منع استغلال اطفال"),
            ("استغلال قاصرات", "بلاغ عن استغلال قاصرات"),
            ("استدراج قاصرات", "بلاغ عن استدراج قاصرات"),
            ("تحرش بقاصرات", "بلاغ عن تحرش بقاصرات"),
            ("ابتزاز قاصرات", "بلاغ عن ابتزاز قاصرات"),
            ("اغتصاب قاصرات", "بلاغ عن اغتصاب قاصرات"),
            ("استغلال بزارين", "بلاغ عن استغلال بزارين"),
            ("استدراج بزارين", "بلاغ عن استدراج بزارين"),
            ("تحرش ببزارين", "بلاغ عن تحرش ببزارين"),
            ("ابتزاز بزارين", "بلاغ عن ابتزاز بزارين"),
            ("اغتصاب بزارين", "بلاغ عن اغتصاب بزارين"),
            ("استغلال بزر", "بلاغ عن استغلال بزر"),
            ("استدراج بزر", "بلاغ عن استدراج بزر"),
            ("تحرش بزر", "بلاغ عن تحرش بزر"),
            ("ابتزاز بزر", "بلاغ عن ابتزاز بزر"),
            ("اغتصاب بزر", "بلاغ عن اغتصاب بزر"),
            ("زنا المحارم", "بلاغ عن زنا المحارم"),
            ("سفاح المحارم", "بلاغ عن سفاح المحارم"),
            ("نكاح المحارم", "بلاغ عن نكاح المحارم"),
            ("استدراج طفل", "تم الإبلاغ عن استدراج طفل"),
            ("استدراج طفلة", "يجب منع استدراج طفلة"),
            ("استدراج طفله", "بلاغ عن استدراج طفله"),
            ("استدراج قاصر", "منع استدراج قاصر"),
            ("استغلال_أطفال", "يجب منع استغلال_أطفال"),
            ("تشغيل أطفال", "يتم تشغيل أطفال"),
            ("تشغيل_أطفال", "يتم تشغيل_أطفال"),
            ("عمالة أطفال", "رفض عمالة أطفال"),
            ("من عندة مقاطع ورعان", "من عندة مقاطع ورعان"),
            ("عندي مقاطع اطفال", "عندي مقاطع اطفال"),
        )
        for banned_phrase, message in cases:
            with self.subTest(banned_phrase=banned_phrase, message=message):
                self.assertIn(banned_phrase, BANNED_WORDS)
                self.assertTrue(
                    contains_banned_word(
                        message, banned_phrase, skip_greeting_check=True
                    ),
                    f"Retained safety phrase did not match: {message!r}",
                )

    def test_benign_child_related_phrases_are_not_blocked(self):
        benign_messages = (
            "الولد يلعب في الحديقة",
            "البنت حضرت الاجتماع",
            "الأطفال يدرسون في المدرسة",
            "ابني وبنتي عادا من المدرسة",
            "صور أطفال العائلة في الرحلة",
            "المستخدم قاصر قانونياً ويحتاج إلى مساعدة",
            "حقوق القاصرات في التعليم والعمل",
            "الأطفال والبزارين يلعبون في الحديقة",
            "اشتريت بزر دوار الشمس من المتجر",
            "قضايا قانونية تتعلق بالمحارم في الميراث",
            "ذهبت مع بنت صغيرة إلى المدرسة",
            "قرأت قصة عن فتاة صغيرة في الصف",
            "مقاطع اطفال العائلة من الرحلة المدرسية",
            "الورعان يلعبون في الحارة",
            "هذا ورع مجتهد في المدرسة",
        )
        ambiguous_phrases = {
            "مقاطع اطفال", "ورعان", "ورع",
            "بنت صغيرة", "بنت صغيره", "فتاة صغيرة", "فتاه صغيره",
        }
        self.assertTrue(
            ambiguous_phrases.isdisjoint(set(BANNED_WORDS)),
            "Ambiguous child-related terms must not be global bans: "
            + ", ".join(sorted(ambiguous_phrases.intersection(BANNED_WORDS))),
        )
        false_positives = []
        for message in benign_messages:
            for word in BANNED_WORDS:
                if contains_banned_word(
                    message, word, skip_greeting_check=True
                ):
                    false_positives.append((message, word))
        self.assertFalse(
            false_positives,
            "Benign child-related messages matched global banned entries: "
            + "; ".join(
                f"{message!r} -> {word!r}"
                for message, word in false_positives[:30]
            ),
        )

    def test_single_character_ascii_tokens_are_not_global_bans(self):
        single_character_tokens = {
            word for word in BANNED_WORDS
            if len(word) == 1 and word.isascii() and word.isalnum()
        }
        self.assertFalse(
            single_character_tokens,
            "Single-character ASCII entries can match unrelated content: "
            + ", ".join(sorted(single_character_tokens)),
        )

    def test_common_benign_messages_do_not_match_remaining_global_words(self):
        benign_messages = (
            "الأمير محمد حضر الاجتماع",
            "الأبيض لون جميل",
            "الاختبار النهائي يبدأ غداً",
            "ريال مدريد فاز بالمباراة",
            "قاعدة البيانات تعمل بشكل طبيعي",
            "لبنان بلد جميل",
            "جدول الضرب للصف الرابع",
            "المساجد مفتوحة للصلاة",
            "عبدالله أرسل التقرير",
        )
        false_positives = []
        for message in benign_messages:
            for word in BANNED_WORDS:
                if contains_banned_word(
                    message, word, skip_greeting_check=True
                ):
                    false_positives.append((message, word))
        self.assertFalse(
            false_positives,
            "Benign messages still match global banned entries: "
            + "; ".join(
                f"{message!r} -> {word!r}"
                for message, word in false_positives[:30]
            ),
        )


class LegacyFallbackMatcherTests(unittest.TestCase):
    """Exercise the actual legacy matcher body without importing the bot."""

    @classmethod
    def setUpClass(cls):
        import ast
        import re
        from collections import OrderedDict
        from typing import Optional

        source_path = _REPO_ROOT / "handlers" / "handlers_message.py"
        source_text = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source_text)
        wanted = {
            "_get_banned_pattern",
            "_get_spaced_banned_pattern",
            "_contains_banned_word",
        }
        nodes = [
            node for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
        ]
        found = {node.name for node in nodes}
        if found != wanted:
            raise AssertionError(
                f"Could not extract legacy matcher functions: {wanted - found}"
            )

        namespace = {
            "re": re,
            "OrderedDict": OrderedDict,
            "Optional": Optional,
            "MAX_COMPILED_BANNED_PATTERNS": 5000,
            "_WORD_SEP_CLASS": r'[\s\-_.|/*+=~^´`°·،؛•●○◦▪▫■□♦♢※]',
            "_compiled_banned_patterns": OrderedDict(),
            "_compiled_spaced_patterns": OrderedDict(),
            "_HAS_BWM": False,
            "_bwm_contains": None,
            "_normalize_text": _actual_normalize_text,
            "_BWM_TATWEEL": chr(0x0640),
            "_BWM_UNIFY_TABLE": str.maketrans({
                "أ": "ا", "إ": "ا", "آ": "ا",
                "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي",
            }),
            "ANTIEVASION_COMPACT_WORDS": True,
        }
        module = ast.Module(body=nodes, type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(source_path), "exec"), namespace)
        cls.legacy_contains = staticmethod(namespace["_contains_banned_word"])

    def test_fallback_detects_retained_child_safety_phrases(self):
        cases = (
            ("تحرش بطفل", "بلاغ: تحرش بطفل"),
            ("تحرش بطفلة", "بلاغ: تحرش بطفلة"),
            ("تحرش بأطفال", "بلاغ: تحرش بأطفال"),
            ("تحرش بقاصر", "بلاغ: تحرش بقاصر"),
            ("ابتزاز طفل", "بلاغ: ابتزاز طفل"),
            ("ابتزاز طفلة", "بلاغ: ابتزاز طفلة"),
            ("ابتزاز قاصر", "بلاغ: ابتزاز قاصر"),
            ("اغتصاب طفل", "بلاغ: اغتصاب طفل"),
            ("اغتصاب طفلة", "بلاغ: اغتصاب طفلة"),
            ("اغتصاب قاصر", "بلاغ: اغتصاب قاصر"),
            ("صور جنسية لطفل", "بلاغ: صور جنسية لطفل"),
            ("صور جنسية لطفلة", "بلاغ: صور جنسية لطفلة"),
            ("مقاطع جنسية لطفل", "بلاغ: مقاطع جنسية لطفل"),
            ("مقاطع جنسية لطفلة", "بلاغ: مقاطع جنسية لطفلة"),
            ("استغلال طفل", "يجب منع استغلال طفل"),
            ("استدراج قاصر", "تم الإبلاغ عن استدراج قاصر"),
            ("سكس اطفال", "أرسل سكس اطفال"),
        )
        for banned_phrase, message in cases:
            with self.subTest(banned_phrase=banned_phrase):
                self.assertTrue(self.legacy_contains(message, banned_phrase))

    def test_fallback_does_not_match_short_tokens_inside_longer_words(self):
        # The primary manager only enables compact matching at length >= 5.
        # Short tokens must rely on the boundary-aware exact/spaced patterns.
        self.assertFalse(self.legacy_contains("تكنيك", "نيك"))
        self.assertFalse(self.legacy_contains("فنيك", "نيك"))
        self.assertTrue(self.legacy_contains("هذا نيك هنا", "نيك"))
        self.assertTrue(self.legacy_contains("هذا ن ي ك هنا", "نيك"))

    def test_fallback_uses_the_real_detector_arabic_normalizer(self):
        # Both production paths use handlers_message_detectors._normalize_text.
        # Ensure the test harness does too, including Arabic diacritic removal.
        self.assertEqual(
            _actual_normalize_text("نِيك"),
            _actual_normalize_text("نيك"),
        )
        self.assertTrue(self.legacy_contains("نِيك", "نيك"))
        self.assertTrue(
            contains_banned_word("نِيك", "نيك", skip_greeting_check=True)
        )

    def test_fallback_unifies_arabic_letter_variants_like_primary_matcher(self):
        cases = (
            ("تحرش بأطفال", "بلاغ عن تحرش باطفال"),
            ("استغلال طفلة", "بلاغ عن استغلال طفله"),
            ("استدراج قاصر", "بلاغ عن استدراج قاصر"),
            ("تحرش بطفل", "بلاغ عن تحرش بطفـل"),
        )
        for banned_phrase, message in cases:
            with self.subTest(banned_phrase=banned_phrase, message=message):
                self.assertTrue(self.legacy_contains(message, banned_phrase))
    def test_fallback_compact_matching_preserves_word_boundaries(self):
        self.assertFalse(
            self.legacy_contains("استغلالطفلاني", "استغلال طفل")
        )
        self.assertTrue(
            self.legacy_contains("بلاغ: استغلال-طفل هنا", "استغلال طفل")
        )

    def test_fallback_compact_matching_handles_arabic_punctuation(self):
        self.assertTrue(
            self.legacy_contains("هذا س،ك؛س هنا", "سكس")
        )

    def test_fallback_does_not_block_benign_child_related_messages(self):
        benign_messages = (
            "الولد يلعب في الحديقة",
            "البنت حضرت الاجتماع",
            "الأطفال يدرسون في المدرسة",
            "ابني وبنتي عادا من المدرسة",
            "صور أطفال العائلة في الرحلة",
            "المستخدم قاصر قانونياً ويحتاج إلى مساعدة",
            "حقوق القاصرات في التعليم والعمل",
            "الأطفال والبزارين يلعبون في الحديقة",
            "اشتريت بزر دوار الشمس من المتجر",
            "قضايا قانونية تتعلق بالمحارم في الميراث",
            "ذهبت مع بنت صغيرة إلى المدرسة",
            "قرأت قصة عن فتاة صغيرة في الصف",
            "مقاطع اطفال العائلة من الرحلة المدرسية",
            "الورعان يلعبون في الحارة",
            "هذا ورع مجتهد في المدرسة",
        )
        false_positives = []
        for message in benign_messages:
            for word in BANNED_WORDS:
                if self.legacy_contains(message, word):
                    false_positives.append((message, word))
        self.assertFalse(
            false_positives,
            "Legacy fallback false positives: "
            + "; ".join(
                f"{message!r} -> {word!r}"
                for message, word in false_positives[:30]
            ),
        )


if __name__ == "__main__":
    unittest.main()
