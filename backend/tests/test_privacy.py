import unittest

from app.services.privacy import mask_phone


class MaskPhoneTests(unittest.TestCase):
    def test_mobile_phone_keeps_only_prefix_and_suffix(self):
        original = "13800138000"
        masked = mask_phone(original)

        self.assertEqual(masked, "138****8000")
        self.assertNotIn(original, masked)

    def test_empty_phone_is_explicit(self):
        self.assertEqual(mask_phone(""), "未提供")

    def test_short_value_is_fully_hidden(self):
        self.assertEqual(mask_phone("1234567"), "****")


if __name__ == "__main__":
    unittest.main()
