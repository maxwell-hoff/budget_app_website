"""The website's side of the web app: signed calls, account deletion, the daily
retention job, and the links (budget_app's docs/web_app/PLAN.md, step 10)."""
import hashlib
import hmac
import json
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from flask_migrate import upgrade
from sqlalchemy import inspect

import web_app
from extensions import db
from models import Subscription, User, WorkspaceRetention, as_utc, utcnow
from serve import create_app
from tests.conftest import log_in_as, make_app

KEY = 'test-internal-key'
PASSWORD = 'correct horse battery'


# --- Signing ------------------------------------------------------------------

def test_signature_matches_the_apps():
    # The same examples are in budget_app's test/test_hosted.py; if either side
    # changes how it signs, both tests fail.
    assert web_app.sign('example-key', 1765000000, 'POST', '/internal/workspaces/42/delete', b'') == (
        't=1765000000,v1=6c9d7a45c93a94834fb3f8ca26996c6c730ce4e4616af4d701f262849fe7b507'
    )
    assert web_app.sign('example-key', 1765000000, 'GET', '/internal/workspaces') == (
        't=1765000000,v1=21dba5dffb5383386c89466747888d838e5fb57fd192c4f93913eb577428406b'
    )


class _FakeAppServer:
    """A tiny stand-in for the web app's internal routes that checks signatures
    the way budget_app's hosted_internal.verify does."""

    def __init__(self):
        self.requests = []
        self.workspaces = [{'user_id': 7, 'last_seen': '2026-12-01T10:00:00Z'}]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _verified(self, body):
                header = self.headers.get(web_app.SIGNATURE_HEADER, '')
                parts = dict(p.split('=', 1) for p in header.split(',') if '=' in p)
                t = int(parts.get('t', '0'))
                message = f'{t}\n{self.command}\n{self.path}\n'.encode() + body
                expected = hmac.new(KEY.encode(), message, hashlib.sha256).hexdigest()
                outer.requests.append((self.command, self.path, self.headers.get('User-Agent')))
                return abs(time.time() - t) <= 300 and hmac.compare_digest(expected, parts.get('v1', ''))

            def do_GET(self):
                if not self._verified(b''):
                    return self._reply(403, {'error': 'bad_signature'})
                self._reply(200, {'workspaces': outer.workspaces})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if not self._verified(body):
                    return self._reply(403, {'error': 'bad_signature'})
                user_id = int(self.path.split('/')[3])
                self._reply(200, {'user_id': user_id, 'existed': True, 'deleted': True})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_server():
    server = _FakeAppServer()
    yield server
    server.close()


def test_signed_calls_reach_the_app(fake_server):
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_INTERNAL_KEY=KEY, WEB_APP_URL=fake_server.url)
    with app.app_context():
        found = web_app.list_workspaces()
        assert found[0]['user_id'] == 7
        assert found[0]['last_seen'].isoformat() == '2026-12-01T10:00:00+00:00'
        assert web_app.delete_workspace(7) is True
    assert [r[:2] for r in fake_server.requests] == [
        ('GET', '/internal/workspaces'), ('POST', '/internal/workspaces/7/delete'),
    ]
    assert all(r[2] == web_app.USER_AGENT for r in fake_server.requests)


def test_wrong_key_is_refused(fake_server):
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_INTERNAL_KEY='not-the-key', WEB_APP_URL=fake_server.url)
    with app.app_context(), pytest.raises(web_app.WebAppUnavailable, match='HTTP 403'):
        web_app.list_workspaces()


def test_unreachable_app_raises():
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_INTERNAL_KEY=KEY, WEB_APP_URL='http://127.0.0.1:9')
    with app.app_context(), pytest.raises(web_app.WebAppUnavailable):
        web_app.list_workspaces()


# --- A fake web app for the rest ----------------------------------------------

class FakeWebApp:
    def __init__(self):
        self.workspaces = {}  # user_id -> last_seen
        self.deleted = []
        self.fail_deletes = False
        self.down = False

    def list_workspaces(self):
        if self.down:
            raise web_app.WebAppUnavailable('GET /internal/workspaces: URLError')
        return [{'user_id': uid, 'last_seen': seen} for uid, seen in self.workspaces.items()]

    def delete_workspace(self, user_id):
        if self.fail_deletes:
            raise web_app.WebAppUnavailable(f'POST /internal/workspaces/{user_id}/delete: HTTP 502')
        self.deleted.append(user_id)
        self.workspaces.pop(user_id, None)
        return True


@pytest.fixture
def fake(monkeypatch):
    fake = FakeWebApp()
    monkeypatch.setattr(web_app, 'list_workspaces', fake.list_workspaces)
    monkeypatch.setattr(web_app, 'delete_workspace', fake.delete_workspace)
    return fake


@pytest.fixture
def wapp():
    return make_app(ACCOUNTS_ENABLED=True, WEB_APP_INTERNAL_KEY=KEY)


def add_user(app, email='user@example.com', status=None, ever=True, period_end=None):
    with app.app_context():
        user = User(email=email)
        user.set_password(PASSWORD)
        db.session.add(user)
        db.session.flush()
        if status is not None or ever:
            db.session.add(Subscription(
                user_id=user.id,
                stripe_customer_id=f'cus_{user.id}',
                status=status,
                current_period_start=(utcnow() - timedelta(days=30)) if ever else None,
                current_period_end=period_end,
            ))
        db.session.commit()
        return user.id


def set_status(app, user_id, status, period_end=None):
    with app.app_context():
        sub = db.session.scalar(db.select(Subscription).filter_by(user_id=user_id))
        sub.status = status
        sub.current_period_end = period_end
        db.session.commit()


def retention_row(app, user_id):
    with app.app_context():
        row = db.session.get(WorkspaceRetention, user_id)
        return None if row is None else {
            'ended_at': row.ended_at, 'first': row.first_reminder_at, 'last': row.last_reminder_at,
        }


def run(app, now):
    with app.app_context():
        return web_app.run_retention(now)


def reminders(app):
    return [m for m in app.extensions.get('mail_outbox', []) if 'will be deleted on' in m['subject']]


# --- Account deletion ---------------------------------------------------------

def delete_account(app, user_id):
    client = app.test_client()
    log_in_as(app, client, user_id)
    return client.post('/account/delete', data={'confirm_email': 'user@example.com', 'current_password': PASSWORD})


def test_deleting_an_account_deletes_its_workspace(wapp, fake):
    user_id = add_user(wapp, ever=False, status=None)
    fake.workspaces[user_id] = utcnow()
    resp = delete_account(wapp, user_id)
    assert resp.status_code == 302
    assert fake.deleted == [user_id]
    assert fake.workspaces == {}


def test_account_is_deleted_even_if_the_app_is_down(wapp, fake):
    user_id = add_user(wapp, ever=False, status=None)
    fake.workspaces[user_id] = utcnow()
    fake.fail_deletes = True
    assert delete_account(wapp, user_id).status_code == 302
    with wapp.app_context():
        assert db.session.get(User, user_id) is None
    # The daily job finds the workspace without an account and deletes it.
    fake.fail_deletes = False
    counts = run(wapp, utcnow())
    assert fake.deleted == [user_id]
    assert counts['deleted'] == 1


def test_no_call_when_not_configured(fake):
    app = make_app(ACCOUNTS_ENABLED=True)
    user_id = add_user(app, ever=False, status=None)
    assert delete_account(app, user_id).status_code == 302
    assert fake.deleted == []


# --- Retention ----------------------------------------------------------------

def test_paid_users_are_kept(wapp, fake):
    user_id = add_user(wapp, status='active', period_end=utcnow() + timedelta(days=20))
    fake.workspaces[user_id] = utcnow() - timedelta(days=400)
    assert run(wapp, utcnow())['deleted'] == 0
    assert retention_row(wapp, user_id) is None


def test_ended_subscription_reminds_at_60_and_83_then_deletes_at_90(wapp, fake):
    start = utcnow()
    user_id = add_user(wapp, status='canceled', period_end=start - timedelta(days=1))
    fake.workspaces[user_id] = start

    run(wapp, start)
    assert retention_row(wapp, user_id)['ended_at'] is not None
    run(wapp, start + timedelta(days=59))
    assert reminders(wapp) == []

    counts = run(wapp, start + timedelta(days=60))
    assert counts['reminded'] == 1
    first = reminders(wapp)
    assert len(first) == 1 and first[0]['subject'].startswith('Your Workbench Budgeting data')
    assert 'Download my data' in first[0]['text']
    assert 'https://app.workbenchbudgeting.com' in first[0]['text']
    run(wapp, start + timedelta(days=61))
    assert len(reminders(wapp)) == 1  # not again

    run(wapp, start + timedelta(days=83))
    assert len(reminders(wapp)) == 2
    assert reminders(wapp)[1]['subject'].startswith('Reminder:')
    run(wapp, start + timedelta(days=89))
    assert fake.deleted == [] and len(reminders(wapp)) == 2

    counts = run(wapp, start + timedelta(days=90))
    assert counts['deleted'] == 1 and fake.deleted == [user_id]
    assert retention_row(wapp, user_id) is None


def test_late_first_run_sends_only_the_last_reminder(wapp, fake):
    start = utcnow()
    user_id = add_user(wapp, status='canceled')
    fake.workspaces[user_id] = start
    run(wapp, start)
    run(wapp, start + timedelta(days=85))  # the job didn't run between day 0 and day 85
    assert len(reminders(wapp)) == 1
    assert reminders(wapp)[0]['subject'].startswith('Reminder:')


def test_resubscribing_clears_the_clock(wapp, fake):
    start = utcnow()
    user_id = add_user(wapp, status='canceled')
    fake.workspaces[user_id] = start
    run(wapp, start)
    run(wapp, start + timedelta(days=60))
    set_status(wapp, user_id, 'active', period_end=start + timedelta(days=100))
    run(wapp, start + timedelta(days=70))
    assert retention_row(wapp, user_id) is None
    # Ending again starts a new 90 days.
    set_status(wapp, user_id, 'canceled', period_end=start + timedelta(days=70))
    later = start + timedelta(days=120)
    run(wapp, later)
    assert as_utc(retention_row(wapp, user_id)['ended_at']) == later
    run(wapp, later + timedelta(days=89))
    assert fake.deleted == []
    run(wapp, later + timedelta(days=90))
    assert fake.deleted == [user_id]


def test_past_due_is_not_ended(wapp, fake):
    user_id = add_user(wapp, status='unpaid')
    fake.workspaces[user_id] = utcnow()
    run(wapp, utcnow() + timedelta(days=200))
    assert retention_row(wapp, user_id) is None and fake.deleted == []


def test_never_subscribed_deleted_90_days_after_last_visit(wapp, fake):
    now = utcnow()
    idle = add_user(wapp, email='idle@example.com', ever=False, status=None)
    recent = add_user(wapp, email='recent@example.com', ever=False, status=None)
    checkout_only = add_user(wapp, email='checkout@example.com', ever=False, status='incomplete_expired')
    fake.workspaces[idle] = now - timedelta(days=90)
    fake.workspaces[recent] = now - timedelta(days=89)
    fake.workspaces[checkout_only] = now - timedelta(days=95)
    counts = run(wapp, now)
    assert sorted(fake.deleted) == sorted([idle, checkout_only])
    assert counts == {'listed': 3, 'deleted': 2, 'failed': 0, 'reminded': 0}
    assert reminders(wapp) == []


def test_workspace_without_account_is_deleted(wapp, fake):
    # E.g. after restoring a backup made before the account was deleted.
    fake.workspaces[999] = utcnow()
    assert run(wapp, utcnow())['deleted'] == 1
    assert fake.deleted == [999]


def test_failed_deletes_are_counted_and_retried(wapp, fake):
    fake.workspaces[999] = utcnow()
    fake.fail_deletes = True
    assert run(wapp, utcnow()) == {'listed': 1, 'deleted': 0, 'failed': 1, 'reminded': 0}
    fake.fail_deletes = False
    assert run(wapp, utcnow())['deleted'] == 1


def test_clock_of_a_vanished_workspace_is_dropped(wapp, fake):
    user_id = add_user(wapp, status='canceled')
    fake.workspaces[user_id] = utcnow()
    run(wapp, utcnow())
    assert retention_row(wapp, user_id) is not None
    del fake.workspaces[user_id]
    run(wapp, utcnow())
    assert retention_row(wapp, user_id) is None


# --- The command --------------------------------------------------------------

def test_command_not_configured():
    app = make_app(ACCOUNTS_ENABLED=True)
    result = app.test_cli_runner().invoke(args=['web-app-retention'])
    assert result.exit_code == 0
    assert 'not set up here' in result.output


def test_command_reports_counts(wapp, fake):
    fake.workspaces[999] = utcnow()
    result = wapp.test_cli_runner().invoke(args=['web-app-retention'])
    assert result.exit_code == 0, result.output
    assert 'Workspaces: 1 listed, 1 deleted, 0 failed (retried next run), 0 reminder(s) sent.' in result.output


def test_command_fails_when_deletes_fail(wapp, fake):
    fake.workspaces[999] = utcnow()
    fake.fail_deletes = True
    result = wapp.test_cli_runner().invoke(args=['web-app-retention'])
    assert result.exit_code == 1
    assert '1 failed' in result.output


def test_command_fails_when_the_app_is_down(wapp, fake):
    fake.down = True
    result = wapp.test_cli_runner().invoke(args=['web-app-retention'])
    assert result.exit_code == 1
    assert "Couldn't reach the web app" in result.output


# --- Migration ----------------------------------------------------------------

def test_migration_creates_the_retention_table(tmp_path):
    app = create_app({'TESTING': True, 'SQLALCHEMY_DATABASE_URI': f"sqlite:///{tmp_path / 'm.db'}"})
    with app.app_context():
        upgrade()
        columns = {c['name'] for c in inspect(db.engine).get_columns('workspace_retention')}
    assert columns == {'user_id', 'ended_at', 'first_reminder_at', 'last_reminder_at', 'created_at'}


# --- Links --------------------------------------------------------------------

def test_links_hidden_when_flag_off():
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_ENABLED=False)
    page = app.test_client().get('/').data
    assert b'Open the web app' not in page
    assert b'/try' not in page
    user_id = add_user(app, ever=False, status=None)
    client = app.test_client()
    log_in_as(app, client, user_id)
    assert b'Open the web app' not in client.get('/account').data
    for path in ('/', '/editorial', '/about'):
        assert b'#download' in app.test_client().get(path).data, path


def test_links_shown_when_flag_on():
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_ENABLED=True, WEB_APP_URL='https://app.example.test')
    page = app.test_client().get('/').data
    assert b'href="https://app.example.test"' in page
    assert b'Open the web app' in page
    assert b'href="https://app.example.test/try"' in page
    user_id = add_user(app, ever=False, status=None)
    client = app.test_client()
    log_in_as(app, client, user_id)
    account = client.get('/account').data
    assert b'Open the web app' in account
    assert b'href="https://app.example.test"' in account


def test_launch_replaces_the_downloads_with_the_web_app():
    """Step 14: with the flag on, the website offers the web app, not installers."""
    app = make_app(ACCOUNTS_ENABLED=True, WEB_APP_ENABLED=True, WEB_APP_URL='https://app.example.test')
    for path in ('/', '/editorial', '/about'):
        page = app.test_client().get(path).data
        assert b'Download for Mac' not in page and b'Download Workbench' not in page, path
        assert b'href="https://app.example.test/try"' in page, path
        assert b'runs on your own computer' not in page, path
    page = app.test_client().get('/').data
    assert b'kept for 90 days' in page and b'stays on your computer' not in page
