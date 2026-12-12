"""The truenas role's key regexes (roles/truenas/defaults/main.yaml), with
made-up keys. The role uses them through Jinja's regex_replace and match,
which are Python's re."""

import pathlib
import re
import unittest

import yaml

DEFAULTS = pathlib.Path(__file__).resolve().parents[2] / "roles/truenas/defaults/main.yaml"
CFG = yaml.safe_load(DEFAULTS.read_text())
KEY_RE, ID_RE = CFG["truenas_key_re"], CFG["truenas_key_id_re"]


def key_id(line):
    return re.sub(ID_RE, r"\1", line)


class KeyId(unittest.TestCase):
    def test_plain_and_comment(self):
        self.assertEqual(key_id("ssh-ed25519 AAAA laptop"), "ssh-ed25519 AAAA")
        self.assertEqual(key_id("ssh-ed25519 AAAA"), "ssh-ed25519 AAAA")

    def test_option_prefix_is_ignored(self):
        self.assertEqual(key_id('from="10.0.0.1" ssh-ed25519 AAAA keep'), "ssh-ed25519 AAAA")

    def test_comments_that_look_like_keys(self):
        self.assertEqual(key_id("ssh-ed25519 AAAA ssh-key for laptop"), "ssh-ed25519 AAAA")
        self.assertEqual(key_id("ssh-ed25519 AAAA sk-yubi spare"), "ssh-ed25519 AAAA")
        self.assertEqual(key_id('from="10.0.0.1" ssh-rsa BBBB sk-yubi spare'), "ssh-rsa BBBB")

    def test_security_key_type(self):
        self.assertEqual(key_id("sk-ssh-ed25519@openssh.com AAAA x"), "sk-ssh-ed25519@openssh.com AAAA")


class KeyLine(unittest.TestCase):
    def test_a_comment_only_value_has_no_key(self):
        self.assertIsNone(re.match(KEY_RE, "# my keys"))
        self.assertIsNone(re.match(KEY_RE, "laptop"))

    def test_any_re_finds_a_key_after_options(self):
        any_re = CFG["truenas_key_any_re"]
        self.assertTrue(re.search(any_re, 'from="10.0.0.1" ssh-ed25519 AAAA keep'))
        self.assertTrue(re.search(any_re, "ssh-ed25519 AAAA"))
        self.assertIsNone(re.search(any_re, "just words"))

    def test_real_lines(self):
        self.assertTrue(re.match(KEY_RE, "ssh-ed25519 AAAA c"))
        self.assertTrue(re.match(KEY_RE, "ecdsa-sha2-nistp256 AAAA"))


if __name__ == "__main__":
    unittest.main()
