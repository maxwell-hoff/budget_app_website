import pytest
from flask import Flask

import serve
from tests.conftest import password_login


def test_gunicorn_target_is_a_flask_app():
    import serve
    assert isinstance(serve.app, Flask)


def test_index_renders(client):
    resp = client.get('/')
    assert resp.status_code == 200
    assert b'Workbench' in resp.data


def test_about_renders(client):
    resp = client.get('/about')
    assert resp.status_code == 200
    assert b'Workbench' in resp.data


@pytest.mark.parametrize('path', ['/', '/about'])
def test_pages_have_link_preview_card(app, client, path):
    app.config['PUBLIC_BASE_URL'] = 'https://workbenchbudgeting.com'
    html = client.get(path).get_data(as_text=True)
    assert '<meta name="twitter:card" content="summary_large_image" />' in html
    image = 'https://workbenchbudgeting.com/static/og-image.png'
    assert f'<meta property="og:image" content="{image}" />' in html
    assert f'<meta name="twitter:image" content="{image}" />' in html
    assert f'<meta property="og:url" content="https://workbenchbudgeting.com{path}" />' in html
    assert client.get('/static/og-image.png').status_code == 200


def test_editorial_landing_page_renders_without_indexing(app, client):
    app.config['PUBLIC_BASE_URL'] = 'https://workbenchbudgeting.com'
    resp = client.get('/editorial')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '<span>big decisions.</span>' in html
    assert 'og:image' not in html
    # Its nav keeps visitors on the editorial page.
    assert 'href="/editorial#download"' in html and 'href="/editorial#story"' in html
    assert '<meta name="robots" content="noindex" />' in html
    assert '<link rel="canonical" href="https://workbenchbudgeting.com/" />' in html


def test_main_landing_page_is_the_classic_design_and_indexed(client):
    html = client.get('/').data
    assert b'The budgeting app for <em>big decisions.</em>' in html
    assert b'/static/classic.css' in html
    assert b'noindex' not in html and b'rel="canonical"' not in html


def test_inner_pages_link_back_to_the_main_landing_page(client):
    html = client.get('/about').data
    assert b'href="/#download"' in html and b'href="/editorial' not in html


PRE_LAUNCH_COPY = [
    b'free to use with your own numbers too',
    b'Automatic bank syncing is $8.99 a month.',
    b'downgrading to free keeps all your data.',
]
LAUNCH_COPY = [
    b'Your own numbers are $8.99 a month, automatic bank syncing included, after a free first week.',
    b'opens again when you resubscribe',
]
LANDING_PAGES = ['/', '/editorial']
SHARED_LANDING_COPY = [
    b"Try Bob's profile <em>for free.</em>",
    b'Bob rents for $1,850 a month and wonders whether to buy.',
    b'id="wb-ctrls"',
    b'href="/download/mac-arm"',
    b'href="/download/windows"',
    b'href="/download/mac-x64"',
    # Chapter III: how each path's monthly spending money is worked out.
    '<tr><th scope="row">Left to spend</th><td>$1,920</td><td>$360</td><td class="is-negative">−$1,040</td></tr>'.encode(),
    # Chapter IV: this month's spending money, matching the Rent path.
    b'$1,920',
]


@pytest.mark.parametrize('path', LANDING_PAGES)
def test_landing_page_keeps_pre_launch_copy_when_accounts_off(client, path):
    html = client.get(path).data
    for phrase in PRE_LAUNCH_COPY + SHARED_LANDING_COPY:
        assert phrase in html, phrase
    for phrase in LAUNCH_COPY:
        assert phrase not in html, phrase
    assert b'href="/login"' not in html


@pytest.mark.parametrize('path', LANDING_PAGES)
@pytest.mark.parametrize('signed_in', [False, True])
def test_landing_page_shows_launch_copy_when_accounts_on(accounts_client, make_user, signed_in, path):
    if signed_in:
        make_user()
        password_login(accounts_client)
    html = accounts_client.get(path).data
    for phrase in LAUNCH_COPY + SHARED_LANDING_COPY:
        assert phrase in html, phrase
    for phrase in PRE_LAUNCH_COPY:
        assert phrase not in html, phrase
    assert (b'href="/account"' in html) == signed_in
    assert (b'href="/login"' in html) == (not signed_in)


@pytest.mark.parametrize('path', ['/', '/editorial', '/about', '/privacy'])
def test_pages_use_the_new_icon(client, path):
    html = client.get(path).data
    assert b'href="/static/favicon.svg"' in html
    assert b'href="/static/apple-touch-icon.png"' in html
    assert client.get('/static/favicon.svg').status_code == 200
    assert client.get('/static/apple-touch-icon.png').status_code == 200


LEGAL_LINKS = (b'href="/privacy"', b'href="/terms"', b'href="/refunds"')


def footer(html):
    start = html.index(b'<footer')
    return html[start:html.index(b'</footer>', start)]


@pytest.mark.parametrize('path, heading, phrases', [
    ('/privacy', b'Privacy Policy', [b'plaid.com/legal/#end-user-privacy-policy', b'stored on our server, in a database kept separately for each account',
                                     b'saves them to your budget on our server', b'Download my data', b'Your budget data: while', b'Limited Use']),
    ('/terms', b'Terms of Service', [b'$8.99 per month', b'Demo profile', b'one free week',
                                     b'your card is charged $8.99', b'kept for <strong>90 days</strong>', b'nothing on your computer is deleted',
                                     b'laws of the State of Illinois']),
    ('/refunds', b'Refund Policy', [b'within 7 days of the charge', b"don't refund partial months"]),
])
def test_legal_pages_render(client, path, heading, phrases):
    resp = client.get(path)
    assert resp.status_code == 200
    assert b'<h1 class="page-hero__title">' + heading + b'</h1>' in resp.data
    assert b'<title>' + heading + b' \xc2\xb7 Workbench Budgeting</title>' in resp.data
    assert f'mailto:{serve.LEGAL_CONTACT_EMAIL}'.encode() in resp.data
    assert b'Last updated' in resp.data
    for phrase in phrases:
        assert phrase in resp.data, phrase
    assert b'noindex' not in resp.data
    assert f'href="{path}" aria-current="page"'.encode() in footer(resp.data)


@pytest.mark.parametrize('path', ['/privacy', '/terms', '/refunds'])
def test_legal_pages_are_public_with_accounts_on(accounts_client, path):
    assert accounts_client.get(path).status_code == 200


def html_pages(client):
    """Every GET route without URL parameters that answers with an HTML page."""
    pages = {}
    for rule in client.application.url_map.iter_rules():
        if 'GET' not in rule.methods or rule.arguments or rule.endpoint == 'static':
            continue
        resp = client.get(rule.rule)
        if resp.mimetype == 'text/html' and resp.status_code in (200, 400):
            pages[rule.rule] = resp.data
        resp.close()
    return pages


def assert_legal_links(pages):
    for path, html in pages.items():
        for link in LEGAL_LINKS:
            assert link in footer(html), (path, link)


def test_every_page_footer_links_legal_pages(client):
    pages = html_pages(client)
    assert {'/', '/editorial', '/about', '/privacy', '/terms', '/refunds'} <= set(pages)
    assert_legal_links(pages)


def test_every_account_page_footer_links_legal_pages(accounts_client, make_user):
    signed_out = html_pages(accounts_client)
    assert {'/login', '/signup', '/forgot-password'} <= set(signed_out)
    assert_legal_links(signed_out)

    make_user()
    password_login(accounts_client)
    signed_in = html_pages(accounts_client)
    assert {'/account', '/app-login'} <= set(signed_in)
    assert_legal_links(signed_in)

    assert_legal_links({'/reset-password/bad': accounts_client.get('/reset-password/bad').data})


@pytest.mark.parametrize('platform', ['mac-arm', 'mac-x64', 'windows'])
def test_download_serves_installer(client, platform):
    resp = client.get(f'/download/{platform}')
    try:
        assert resp.status_code == 200
        assert resp.headers['Content-Disposition'].startswith('attachment;')
    finally:
        resp.close()


def test_download_unknown_platform_404(client):
    assert client.get('/download/linux').status_code == 404


def test_notify_accepts_email(client):
    resp = client.post('/notify', json={'email': 'someone@example.com'})
    assert resp.status_code == 200
    assert resp.get_json() == {'ok': True}


def test_notify_rejects_bad_email(client):
    resp = client.post('/notify', json={'email': 'nope'})
    assert resp.status_code == 400
