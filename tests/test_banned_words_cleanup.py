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
finally:
    for _name in tuple(sys.modules):
        if _name == "handlers" or _name.startswith("handlers."):
            sys.modules.pop(_name, None)
    sys.modules.update(_saved_handlers_modules)


class BannedWordsCleanupTests(unittest.TestCase):
    def test_common_innocent_words_are_not_global_bans(self):
        innocent_words = {
            "ولد", "امي", "ابي", "اختي", "ملكة", "عبد", "لبن",
            "ريال", "بوس", "قات", "سباب", "يسب", "لكم", "ضرب",
            "قاعدة", "مساج", "مستحي", "فار", "سيد", "a", "/start",
            "[تم إزالة الرابط المشبوه]",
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

    def test_retained_child_safety_phrases_match_real_messages(self):
        # Cover distinct retained protections: explicit exploitation, sexual
        # content involving minors, grooming-style solicitation, and child
        # trafficking/labour. These are representative regressions, not an
        # assertion that every possible wording is covered.
        cases = (
            ("أريد بنت 15سنه", "أريد بنت 15سنه"),
            ("اريد بنت صغيره اعلمها", "اريد بنت صغيره اعلمها"),
            ("سكس اطفال", "أرسل سكس اطفال"),
            ("نيك اطفال", "وجدنا نيك اطفال في الرسالة"),
            ("مقاطع اطفال", "هل عندك مقاطع اطفال"),
            ("بنت صغيرة", "أبحث عن بنت صغيرة"),
            ("فتاة صغيرة", "أبحث عن فتاة صغيرة"),
            ("قاصر", "استهداف قاصر"),
            ("قاصرات", "استهداف قاصرات"),
            ("استغلال أطفال", "يجب منع استغلال أطفال"),
            ("استغلال طفل", "يجب منع استغلال طفل"),
            ("استغلال طفلة", "يجب منع استغلال طفلة"),
            ("استغلال طفله", "يجب منع استغلال طفله"),
            ("استغلال اطفال", "يجب منع استغلال اطفال"),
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

    def test_benign_mentions_of_children_are_not_blocked_by_removed_single_words(self):
        benign_messages = (
            "الولد يلعب في الحديقة",
            "البنت حضرت الاجتماع",
            "الأطفال يدرسون في المدرسة",
            "ابني وبنتي عادا من المدرسة",
            "صور أطفال العائلة في الرحلة",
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


if __name__ == "__main__":
    unittest.main()
