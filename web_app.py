"""The website's side of the web app (app.workbenchbudgeting.com; budget_app's
docs/web_app/PLAN.md, step 10).

The web app keeps each user's budgets in a workspace on its own server. This site
is the source of truth for accounts and subscriptions, so it decides when a
workspace goes, as `docs/security/web_app_data.md` ("How long we keep it") says:

- **Account deleted:** at once (`delete_workspace_quietly`, called by
  `account.delete_user_everywhere`); if the app can't be reached, the daily job
  finds the workspace without an account and deletes it.
- **Subscription ended:** reminder emails at day 60 and day 83, deletion at day 90.
  Day 0 is the first daily run that sees the subscription ended (at most a day
  late; never earlier than the workspace existed). Access again (resubscribing)
  clears the clock.
- **Never subscribed:** deleted 90 days after the last visit (the app reports it).
- **After a backup restore:** the next run deletes every restored workspace whose
  account no longer exists. Run it right after a restore.

The daily job is `flask web-app-retention` (a Render Cron Job). It asks the app
for its workspaces and deletes through the app, over two calls signed with
`WEB_APP_INTERNAL_KEY` (the app's `backend/hosted_internal.py` checks them;
`API_CONTRACT.md`, "Web app internal API"). Anything that fails is retried on
the next run, because the next run sees the workspace again.

`WEB_APP_ENABLED` is the launch switch: it shows the links to the web app and replaces the
download buttons on every page (templates only; nothing here depends on it).
"""
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import timedelta

import click
from flask import current_app
from flask.cli import with_appcontext

from billing import has_paid_access, subscription_ended
from extensions import db
from mailer import try_send_email
from models import User, WorkspaceRetention, as_utc, utcnow
from security_log import log_event

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = 'X-Workbench-Signature'
USER_AGENT = 'workbench-budgeting/1.0'
TIMEOUT_SECONDS = 15

RETENTION = timedelta(days=90)
FIRST_REMINDER = timedelta(days=60)
LAST_REMINDER = timedelta(days=83)
IDLE_LIMIT = timedelta(days=90)  # accounts that never subscribed


class WebAppUnavailable(Exception):
    """The web app couldn't be reached or answered with an error."""


def init_web_app(app):
    app.cli.add_command(retention_command)


def configured():
    return bool(current_app.config.get('WEB_APP_INTERNAL_KEY'))


# --- Signed calls -------------------------------------------------------------

def sign(key, timestamp, method, path, body=b''):
    """The X-Workbench-Signature value. Must match budget_app's
    backend/hosted_internal.py `sign` (both repos test the same example)."""
    message = f'{int(timestamp)}\n{method.upper()}\n{path}\n'.encode() + (body or b'')
    digest = hmac.new(key.encode(), message, hashlib.sha256).hexdigest()
    return f't={int(timestamp)},v1={digest}'


def _call(method, path):
    key = current_app.config['WEB_APP_INTERNAL_KEY']
    url = current_app.config['WEB_APP_URL'] + path
    request = urllib.request.Request(
        url,
        data=b'' if method == 'POST' else None,
        method=method,
        headers={
            SIGNATURE_HEADER: sign(key, time.time(), method, path),
            'User-Agent': USER_AGENT,
            'Accept': 'application/json',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as exc:
        raise WebAppUnavailable(f'{method} {path}: HTTP {exc.code}') from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise WebAppUnavailable(f'{method} {path}: {type(exc).__name__}') from None


def list_workspaces():
    """[{'user_id': int, 'last_seen': aware datetime or None}] from the app."""
    from datetime import datetime

    found = []
    for item in _call('GET', '/internal/workspaces').get('workspaces', []):
        try:
            user_id = int(item['user_id'])
        except (KeyError, TypeError, ValueError):
            continue
        last_seen = None
        try:
            last_seen = as_utc(datetime.fromisoformat(str(item.get('last_seen')).replace('Z', '+00:00')))
        except ValueError:
            pass
        found.append({'user_id': user_id, 'last_seen': last_seen})
    return found


def delete_workspace(user_id):
    """Delete a user's workspace on the app. True once it's gone (or never existed)."""
    result = _call('POST', f'/internal/workspaces/{int(user_id)}/delete')
    return bool(result.get('deleted'))


def delete_workspace_quietly(user_id, reason):
    """Try to delete a workspace now; on failure, log it (the daily job retries)."""
    if not configured():
        return False
    try:
        deleted = delete_workspace(user_id)
    except WebAppUnavailable as exc:
        logger.warning('Deleting the web app workspace of user %s failed (%s); the daily job retries', user_id, exc)
        return False
    if deleted:
        log_event('web_workspace_deleted', user_id, reason=reason)
    return deleted


# --- Retention ----------------------------------------------------------------

def ever_subscribed(user):
    """They started a subscription (a trial counts), not just opened checkout."""
    sub = user.subscription
    return sub is not None and (sub.trial_used_at is not None or sub.current_period_start is not None)


def deletion_date(retention):
    return as_utc(retention.ended_at) + RETENTION


def _date(value):
    return f'{value:%B} {value.day}, {value.year}'


def send_reminder(user, retention, last):
    """The day-60 or day-83 email. True if it was sent."""
    when = _date(deletion_date(retention))
    base = current_app.config.get('PUBLIC_BASE_URL') or 'https://workbenchbudgeting.com'
    subject = (
        f'Reminder: your Workbench Budgeting data will be deleted on {when}'
        if last else f'Your Workbench Budgeting data will be deleted on {when}'
    )
    text = (
        'Hi,\n\n'
        f'Your Workbench Budgeting subscription ended on {_date(as_utc(retention.ended_at))}. '
        f'We keep your budgets in the web app for 90 days after that, so they will be deleted on {when}.\n\n'
        f'To keep using them, subscribe again from your account: {base}/account\n'
        'To keep a copy, open the web app and choose Download my data: '
        f"{current_app.config['WEB_APP_URL']}\n\n"
        "If you don't need them, you don't have to do anything.\n\n"
        'Workbench Budgeting\n'
    )
    return try_send_email(user.email, subject, text)


def apply_retention(workspace, user, now):
    """What to do with one workspace: 'delete', 'remind', or None. Updates the
    user's retention row (the caller commits)."""
    if user is None:
        return 'delete'  # the account is gone (deleted, or deleted since a restored backup)
    retention = db.session.get(WorkspaceRetention, user.id)
    if has_paid_access(user, now):
        if retention is not None:
            db.session.delete(retention)  # subscribed again: the clock stops
        return None
    if ever_subscribed(user):
        if not subscription_ended(user, now):
            return None  # locked while a payment can still fix it (past_due, unpaid)
        if retention is None:
            retention = WorkspaceRetention(user_id=user.id)
            db.session.add(retention)
        if retention.ended_at is None:
            retention.ended_at = now
        age = now - as_utc(retention.ended_at)
        if age >= RETENTION:
            return 'delete'
        if age >= LAST_REMINDER and retention.last_reminder_at is None:
            return 'remind'
        if age >= FIRST_REMINDER and retention.first_reminder_at is None and retention.last_reminder_at is None:
            return 'remind'
        return None
    last_seen = workspace.get('last_seen')
    if last_seen is not None and now - last_seen >= IDLE_LIMIT:
        return 'delete'
    return None


def run_retention(now=None):
    """One pass over the app's workspaces. Returns counts."""
    now = now or utcnow()
    workspaces = list_workspaces()
    ids = [w['user_id'] for w in workspaces]
    users = {u.id: u for u in db.session.scalars(db.select(User).where(User.id.in_(ids)))} if ids else {}
    counts = {'listed': len(workspaces), 'deleted': 0, 'failed': 0, 'reminded': 0}
    for workspace in workspaces:
        user_id = workspace['user_id']
        user = users.get(user_id)
        action = apply_retention(workspace, user, now)
        db.session.commit()
        if action == 'remind':
            retention = db.session.get(WorkspaceRetention, user_id)
            last = now - as_utc(retention.ended_at) >= LAST_REMINDER
            if send_reminder(user, retention, last):
                if last:
                    retention.last_reminder_at = now
                else:
                    retention.first_reminder_at = now
                db.session.commit()
                counts['reminded'] += 1
                log_event('web_workspace_reminder', user_id, last=last)
        elif action == 'delete':
            reason = 'account_gone' if user is None else (
                'retention_ended' if ever_subscribed(user) else 'never_subscribed_idle'
            )
            try:
                deleted = delete_workspace(user_id)
            except WebAppUnavailable as exc:
                logger.warning('Deleting the web app workspace of user %s failed: %s', user_id, exc)
                deleted = False
            if deleted:
                counts['deleted'] += 1
                log_event('web_workspace_deleted', user_id, reason=reason)
                retention = db.session.get(WorkspaceRetention, user_id)
                if retention is not None:
                    db.session.delete(retention)
                    db.session.commit()
            else:
                counts['failed'] += 1
    # Clocks of workspaces that are gone.
    listed = set(ids)
    for retention in db.session.scalars(db.select(WorkspaceRetention)).all():
        if retention.user_id not in listed:
            db.session.delete(retention)
    db.session.commit()
    return counts


@click.command('web-app-retention')
@with_appcontext
def retention_command():
    """Delete web app workspaces whose time is up, and send the deletion reminders."""
    if not configured():
        click.echo('The web app is not set up here (WEB_APP_INTERNAL_KEY is empty); nothing to do.')
        return
    try:
        counts = run_retention()
    except WebAppUnavailable as exc:
        raise click.ClickException(f"Couldn't reach the web app ({exc}). Nothing was deleted; run it again later.")
    click.echo(
        f"Workspaces: {counts['listed']} listed, {counts['deleted']} deleted, "
        f"{counts['failed']} failed (retried next run), {counts['reminded']} reminder(s) sent."
    )
    if counts['failed']:
        raise SystemExit(1)
