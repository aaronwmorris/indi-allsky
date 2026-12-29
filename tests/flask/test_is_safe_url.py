import pytest

from indi_allsky.flask.auth_views import is_safe_url


@pytest.mark.parametrize('url,allowed,require_https,expected', [
    ('/redirect/target', {'example.com'}, False, True),
    ('/config?tab=camera#foo', {'example.com'}, False, True),
    ('//example.com/redirect/target', {'example.com', 'www.example.com'}, False, True),
    ('http://example.com/redirect/target', {'example.com'}, False, True),
    ('https://EXAMPLE.COM/redirect/target', {'example.com'}, True, True),
    ('http://example.com/redirect/target', {'example.com'}, True, False),
    ('//example.com/redirect/target', {'example.com'}, True, False),
    ('//evil.net/redirect/target', {'example.com'}, False, False),
    ('///evil.net/redirect/target', {'example.com'}, False, False),
    ('\\\\evil.net/redirect/target', {'example.com'}, False, False),
    ('https://evil.net/redirect/target', {'example.com'}, False, False),
    ('https://user@example.com/redirect', {'example.com'}, False, False),
    ('javascript:alert(1)', {'example.com'}, False, False),
    ('data:text/html,<script>alert(1)</script>', {'example.com'}, False, False),
    ('/ok\r\nSet-Cookie: evil=1', {'example.com'}, False, False),
    ('/ok\t/evil', {'example.com'}, False, False),
    ('', {'example.com'}, False, False),
    (None, {'example.com'}, False, False),
    ('/relative', 'Example.COM', False, True),
    ('https://example.com/path', 'Example.COM', False, True),
    ('https://evil.net/path', 'Example.COM', False, False),
])
def test_is_safe_url(url, allowed, require_https, expected):
    assert is_safe_url(url, allowed, require_https=require_https) is expected
