import unittest

from browser.policy import UrlPolicy
from core.errors import PermissionDeniedError


def allowed(policy, url):
    try:
        policy.check(url)
        return True
    except PermissionDeniedError:
        return False


class SchemeAndFormTests(unittest.TestCase):
    def setUp(self):
        self.p = UrlPolicy(resolver=lambda h: ["93.184.216.34"])

    def test_public_http_and_https_are_allowed(self):
        for url in ("https://example.com/a?b=1", "http://sub.example.org:8080/path#x", "https://EXAMPLE.com",
                    "http://93.184.216.34/", "http://[2606:2800:220:1::1]/", "http://8.8.8.8/", "https://example.com./"):
            self.assertTrue(allowed(self.p, url), url)

    def test_other_schemes_and_malformed_urls_are_refused(self):
        for url in ("ftp://example.com/", "file:///etc/passwd", "javascript:alert(1)", "data:text/html,x", "view-source:http://example.com",
                    "chrome://settings", "about:blank", "example.com", "//example.com", "", "   ", "http:///nohost",
                    "http://example.com:99999/", "http://user@example.com/", "http://user:pw@example.com/", "mailto:a@b.c"):
            self.assertFalse(allowed(self.p, url), url)

    def test_messages_explain_the_reason(self):
        for url, needle in (("file:///x", "Only http and https"), ("http://u:p@example.com", "user name or password"),
                            ("http:///x", "no host")):
            with self.assertRaisesRegex(PermissionDeniedError, needle):
                self.p.check(url)


class PrivateAddressTests(unittest.TestCase):
    def setUp(self):
        self.p = UrlPolicy(resolver=lambda h: ["93.184.216.34"])

    def test_internal_hosts_and_addresses_are_blocked(self):
        for url in ("http://localhost/", "http://LOCALHOST:3000/", "http://app.localhost/", "http://router.local/", "http://db.internal/",
                    "http://printer.lan/", "http://127.0.0.1/", "http://127.1.2.3/", "http://10.0.0.1/", "http://172.16.0.1/",
                    "http://172.31.255.255/", "http://192.168.0.1/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/",
                    "http://100.64.0.1/", "http://[::1]/", "http://[fe80::1]/", "http://[fc00::1]/", "http://[::ffff:127.0.0.1]/",
                    "http://224.0.0.1/"):
            self.assertFalse(allowed(self.p, url), url)

    def test_numeric_disguises_are_decoded(self):
        for url in ("http://0x7f.1/", "http://2130706433/", "http://017700000001/", "http://0177.0.0.1/", "http://127.1/", "http://0xA9FEA9FE/"):
            self.assertFalse(allowed(self.p, url), url)
        self.assertTrue(allowed(self.p, "http://0x08080808/"))               # decodes to a public address

    def test_names_that_resolve_to_private_addresses_are_blocked_and_cached(self):
        calls = []
        def resolver(host):
            calls.append(host)
            return {"sneaky.example": ["10.1.2.3"], "mixed.example": ["93.184.216.34", "192.168.1.5"], "fine.example": ["93.184.216.34"]}[host]
        p = UrlPolicy(resolver=resolver)
        self.assertFalse(allowed(p, "http://sneaky.example/"))
        self.assertFalse(allowed(p, "http://mixed.example/"))               # one private answer is enough
        self.assertTrue(allowed(p, "http://fine.example/"))
        allowed(p, "http://sneaky.example/x")
        self.assertEqual(calls.count("sneaky.example"), 1)                  # looked up once
        with self.assertRaisesRegex(PermissionDeniedError, "resolves to a private address"):
            p.check("http://sneaky.example/")

    def test_unresolvable_names_are_left_to_the_browser(self):
        def resolver(host):
            raise OSError("no dns")
        self.assertTrue(allowed(UrlPolicy(resolver=resolver), "http://nowhere.invalid/"))     # it cannot connect either

    def test_allow_private_lifts_only_the_private_rule(self):
        p = UrlPolicy(allowed_domains=("example.com",), allow_private=True)
        self.assertFalse(allowed(p, "http://127.0.0.1/"))                   # still not on the domain list
        p2 = UrlPolicy(allow_private=True)
        for url in ("http://127.0.0.1/", "http://localhost/", "http://192.168.1.1/"):
            self.assertTrue(allowed(p2, url), url)
        self.assertFalse(allowed(p2, "file:///etc/passwd"))                 # schemes are always enforced


class DomainAllowlistTests(unittest.TestCase):
    def setUp(self):
        self.p = UrlPolicy(allowed_domains=("example.com", "github.com"), resolver=lambda h: ["93.184.216.34"])

    def test_exact_and_subdomains_only(self):
        for url in ("https://example.com/", "https://a.b.example.com/x", "https://A.EXAMPLE.COM/", "https://example.com./", "https://github.com/x"):
            self.assertTrue(allowed(self.p, url), url)

    def test_lookalikes_are_refused(self):
        for url in ("https://notexample.com/", "https://example.com.evil.net/", "https://evilexample.com/", "https://example.org/",
                    "https://exampleXcom/", "https://127.0.0.1/", "https://sub.github.com.attacker.io/"):
            self.assertFalse(allowed(self.p, url), url)

    def test_subresource_check_ignores_the_domain_list_but_not_private_hosts(self):
        self.p.check_private_only("https://cdn.otherdomain.com/lib.js")
        with self.assertRaises(PermissionDeniedError):
            self.p.check_private_only("http://192.168.1.1/admin")


class NoBrowserForDeniedUrlsTests(unittest.TestCase):
    def test_a_denied_url_never_starts_a_browser(self):
        import tempfile
        from pathlib import Path

        from browser.browser_manager import BrowserManager
        tmp = Path(tempfile.mkdtemp())
        bm = BrowserManager(UrlPolicy(), tmp / "d", tmp / "s", headless=True)
        for call in (lambda: bm.goto("http://192.168.1.1/"), lambda: bm.goto("file:///etc/passwd"),
                     lambda: bm.tabs("new", url="http://169.254.169.254/")):
            with self.assertRaises(PermissionDeniedError):
                call()
        self.assertEqual((bm._worker, bm.is_open), (None, False))        # no thread, no browser


if __name__ == "__main__":
    unittest.main()
