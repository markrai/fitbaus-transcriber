"""Real synthesis defects that risk-v3 must keep flagging: the seven defective starts of the original qualification gate
(Phase 3) and the twelve faults the owner confirmed by ear (Phase 5D). A few words around each fault, with what the
production recogniser wrote. These are development cases. They show that nothing is lost, not how well the policy does
on new text."""
import unittest
from transcriber import narrator_policy
from transcriber.narrator_content import content_verdict


RULES = narrator_policy.registered("mlx-b8d4-spoken-v1-r2")["verification"]
# (segment, words before, expected, first reading, second reading, disposition, where the first flagged words are)
ORIGINAL_SEVEN = [
    (58, "the Iranian emperor Hormezd IV (r.", "579–590).37 Tiberios brought al-Mundhir to Constantinople",
     "37. Tiberius brought Almundia to Constantinople",
     "the Iranian emperor Hormetz IV in 590. 37. Tiberius brought Almundia to Constantinople", "reject", "579"),
    (135, "a powerful word picture that excited their", "emotions. So too did the Qur’an.", "Episod in the Quran.",
     "a powerful word picture that excited their epizan in the Quran.", "reject", "emotions"),
    (141, "the rhetorician Lucius Lactantius (ca.", "250–320), who taught in Nicomedia, wrote",
     "Paphtheim 120, who taught in Nicomedia, wrote",
     "the rhetorician Lucius Lactantius, who taught in Nicomedia, wrote", "reject", "250"),
    (211, "when Cyrus the Great (d.", "529 BCE) of Iran, having conquered Mesopotamia",
     "Antuantyne BCE of Iran, having conquered Mesopotamia",
     "when Cyrus the Great, and when Tyne BCE of Iran, having conquered Mesopotamia", "reject", "529"),
    (247, "in a bid to unite much of", "the city behind him.", "the Hacidhi behind him.",
     "in a bid to unite much of the city behind him.", "review", "city"),
    (307, "Church father Gregory of Nazianzos (d.", "390) had maintained that a praiseworthy war",
     "had maintained that a praiseworthy war",
     "Church father Gregory of Nazianzos had maintained that a praiseworthy war", "reject", "390"),
    (322, "but placing it for the first", "time on the battlefield.", "on the battlefield.",
     "but placing it for the first on the battlefield.", "reject", "time"),
]
# (clip, expected, first reading, second reading or None where none was kept, disposition)
CONFIRMED_BY_EAR = [
    (1, "monotheism or submission (islam) but had not yet", "monotheism or submission, but had not yet",
     "monotheism or submission, but had not yet", "reject"),
    (2, "to increase their faith” (Success 48:4). In a state", "to increase their faith. 4. In a state",
     "to increase their faith. 4. In a state", "reject"),
    (3, "for others their “conversion” was superficial", "for others, their quote on Goshen was superficial",
     "for others, their quote on Goshen was superficial", "reject"),
    (4, "for the purpose of “uniting the hearts.”", "for the purpose of unyonented arts.",
     "for the purpose of unyarneted arts. Thank you.", "reject"),
    (5, "allied with Muhammad.39 MECCA HAD ATTEMPTED three times", "allied with Muhammad. 39. Hocunah. Mecca had attempted three times",
     None, None),
    (6, "battlefield anyway (Repentance 9:42–47, 101).", "battlefield anyway. Repentance 9, 42, Sotu 47, 101",
     "battlefield anyway. Repentance 9.42.47.101", "review"),
    (7, "the emperor Herakleios (r. 610–641) and indeed", "the emperor Heraclius, were our 610 to 641, and indeed", None, None),
    (8, "al-Zubayr (c. 645–715) and others", "al-Zubayr, C. 6545, 7510, and others", None, None),
    (9, "Campbell, of the Lick Observatory, have shown", "of the Lick Observatory have shown",
     "of the Lick Observatory have shown", "reject"),
    (10, "Oceanus Procellarum. I. Mare Humorum. J. Mare Nubium.", "Oceanus Procellarum. Ind. Engdav. Mare Humorum. j marae nubium",
     "Oceanus Procellarum. int engdav mare humorum j mare nubium", "reject"),
    (11, "by Philip (flourished 993–1002) and copied twice", "by Philip, flourished 993 to 1000 Turodi, and copied twice",
     "by philip flourished nine ninety three to thousand to rody and copied twice", "reject"),
    (12, "by Blanche (flourished 1473–1496) and copied twice", "by Blanche, flourished 1473, 1.1, and copied twice",
     "by Blanche, flourished 1473, 1.1, and copied twice", "reject"),
]


def judge(expected, first, second, context="", inside=False):
    return content_verdict(RULES, expected, first, {"inside": inside, "context_text": context,
                                                    "corroborate": lambda: {"transcript": second, "context": "previous"}})


class FidelityRegressionTests(unittest.TestCase):
    def test_the_seven_original_gate_examples_are_flagged_at_the_fault(self):
        for segment, context, expected, first, second, disposition, fault in ORIGINAL_SEVEN:
            with self.subTest(segment=segment):
                result, reasons, evidence = judge(expected, first, second, context, inside=True)
                self.assertEqual(result, disposition, reasons)
                self.assertTrue(any(fault in row["expected"] for row in evidence["differences"]), evidence["differences"])

    def test_the_faults_confirmed_by_ear_are_not_accepted(self):
        for clip, expected, first, second, disposition in CONFIRMED_BY_EAR:
            with self.subTest(clip=clip):
                if second is not None:
                    self.assertEqual(judge(expected, first, second)[0], disposition)
                else:  # no second reading was kept: neither a confirming nor a clean one may lead to acceptance
                    for reading in (first, expected):
                        self.assertNotEqual(judge(expected, first, reading)[0], "accept")


if __name__ == "__main__":
    unittest.main()
