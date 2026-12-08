"""Log in to Bluesky by reusing a saved session.

Bluesky limits password logins (createSession): a refused login on 28
November 2026 reported 10 a day. So the session is saved after every login
and refresh, and the password is read only when there is no saved session or
the saved one is refused. A network or server fault is not a refusal: the
same session is tried again, and no password login is spent on it.

Nor is any other error. On 8 December 2026 Bluesky marked @seoulsky's handle
invalid, and the profile lookup that follows every login failed with "Profile
not found". The saved session was fine, but it was counted as refused, so every
five-minute run spent a password login that failed the same way: 22 in a
day. Now only a refused token (`token_refused`) reads the password; anything
else is raised for the run to log.

A failed login also mails him (9 December 2026, his ask), once until a login
works again: `<session file>.alerted` marks that the mail has gone, and the
next good login deletes it. The subject is `[bot health] <handle>: login
FAILED, <error>`, which Mail files with the health check's own mail.

The session file holds live tokens. It is gitignored and mode 600.
The same file is copied into each repo that uses it; keep the copies alike.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ESTATE_MAIL = Path.home() / 'Scripts' / 'estate_mail.py'


def save_session(text, path):
    """Write the session string, readable by this user only."""
    path = Path(path)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.touch(mode=0o600)
    tmp.chmod(0o600)
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(path)


def read_session(path):
    try:
        return Path(path).read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        return ''
    except (OSError, ValueError) as exc:
        print(f'saved session unreadable ({type(exc).__name__})')
        return ''


TOKEN_ERRORS = {'ExpiredToken', 'InvalidToken', 'AuthenticationRequired', 'AuthMissing'}


def token_refused(exc):
    """True if Bluesky refused the saved tokens themselves, so only a new
    password login can help. A malformed session string counts too."""
    from atproto import exceptions
    if isinstance(exc, (ValueError, exceptions.UnauthorizedError)):
        return True
    if isinstance(exc, exceptions.BadRequestError):
        content = getattr(exc.response, 'content', None)
        return getattr(content, 'error', None) in TOKEN_ERRORS
    return False


def send_alert(subject, body):
    """Best effort: a mail that will not send must not hide the login error."""
    try:
        r = subprocess.run([sys.executable, str(ESTATE_MAIL), subject], input=body,
                           capture_output=True, text=True, timeout=60)
        print('login failure mailed' if r.returncode == 0
              else f'login failure mail not sent: {r.stderr.strip()[:200]}')
    except Exception as exc:
        print(f'login failure mail not sent ({type(exc).__name__}: {exc})')


def login(handle, password, session_path, client_class=None, retries=4, sleep=time.sleep,
          alert=send_alert):
    """`_login`, plus one mail per run of failed logins (see the top)."""
    marker = Path(session_path).with_name(Path(session_path).name + '.alerted')
    try:
        client = _login(handle, password, session_path, client_class, retries, sleep)
    except Exception as exc:
        if not marker.exists():
            detail = str(exc)[:1500] or '(no message)'
            alert(f'[bot health] {handle}: login FAILED, {type(exc).__name__}',
                  f'{handle} could not log in to Bluesky, so this run did not post.\n\n'
                  f'{type(exc).__name__}: {detail}\n\n'
                  f'No further mail until a login works again. Session file: {session_path}\n')
            try:
                marker.touch()
            except OSError:
                pass
        raise
    marker.unlink(missing_ok=True)
    return client


def _login(handle, password, session_path, client_class=None, retries=4, sleep=time.sleep):
    """A logged-in client. `password` is a function, called only if needed.

    Only logging in is retried, and only on a network fault (or, with a saved
    session, a server fault). Nothing here posts."""
    from atproto import Client, exceptions
    client_class = client_class or Client

    def fresh():
        c = client_class()

        # A plain function: the library silently ignores bound methods here.
        def keep(event, session):
            try:
                save_session(session.export(), session_path)
            except OSError as exc:     # never lose a post over the cache
                print(f'could not save the session ({type(exc).__name__}: {exc})')

        c.on_session_change(keep)
        return c

    refused = None      # the saved string Bluesky would not take
    secret = None
    last = None
    for attempt in range(retries):
        # Read every time: a password login that then lost the network has
        # already saved a session, and the next try should use it.
        saved = read_session(session_path)
        if saved and saved != refused:
            try:
                c = fresh()
                c.login(session_string=saved)
                return c
            except (exceptions.NetworkError, exceptions.RequestException) as exc:
                last = exc
                print(f'login attempt {attempt + 1}/{retries} failed ({type(exc).__name__})')
                if attempt + 1 < retries:
                    sleep(2 * (attempt + 1))
                continue
            except (exceptions.AtProtocolError, ValueError) as exc:
                if not token_refused(exc):
                    print(f'saved session not refused, but login failed ({type(exc).__name__}); '
                          'no password login spent')
                    raise
                print(f'saved session refused ({type(exc).__name__}); using the password')
                refused = saved
        if secret is None:
            secret = password()
        try:
            c = fresh()
            c.login(handle, secret)
            print('logged in with the password')
            return c
        except exceptions.NetworkError as exc:
            last = exc
            print(f'login attempt {attempt + 1}/{retries} failed ({type(exc).__name__})')
            if attempt + 1 < retries:
                sleep(2 * (attempt + 1))
    raise last
