"""bsky_session against a fake client: no network, no Keychain."""
import tempfile
import unittest
from pathlib import Path

from atproto import exceptions

import bsky_session as B


class FakeSession:
    def __init__(self, text):
        self.text = text

    def export(self):
        return self.text


def fake_client(log, session_errors=(), password_errors=(), refresh_to=None, profile_errors=()):
    """Errors are raised one per call, in order. `profile_errors` fire after
    createSession has succeeded and the session has been handed out."""
    session_errors, password_errors = list(session_errors), list(password_errors)
    profile_errors = list(profile_errors)

    class Fake:
        def __init__(self):
            self.callbacks = []

        def on_session_change(self, callback):
            import inspect
            # What the real library does: anything else is silently dropped.
            if inspect.isfunction(callback):
                self.callbacks.append(callback)

        def _emit(self, text):
            for callback in self.callbacks:
                callback('event', FakeSession(text))

        def login(self, handle=None, password=None, session_string=None):
            if session_string:
                log.append(('session', session_string))
                if session_errors:
                    error = session_errors.pop(0)
                    if error:
                        raise error
                if refresh_to:
                    self._emit(refresh_to)
            else:
                log.append(('password', handle, password))
                if password_errors:
                    error = password_errors.pop(0)
                    if error:
                        raise error
                self._emit('created-session')
                if profile_errors:
                    raise profile_errors.pop(0)

    return Fake


class TestLogin(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / '.bsky_session'
        self.log = []
        self.mails = []

    def tearDown(self):
        self.dir.cleanup()

    def login(self, client, password=lambda: 'pw'):
        return B.login('h.test', password, self.path, client_class=client, sleep=lambda s: None,
                       alert=lambda subject, body: self.mails.append((subject, body)))

    def test_failed_login_mails_once_until_a_login_works(self):
        error = lambda: bad_request('InvalidRequest', 'Profile not found')
        for _ in range(3):
            self.path.write_text('saved')
            with self.assertRaises(exceptions.BadRequestError):
                self.login(fake_client(self.log, session_errors=[error()]), password=self.no_password)
        self.assertEqual(len(self.mails), 1)
        subject, body = self.mails[0]
        self.assertEqual(subject, '[bot health] h.test: login FAILED, BadRequestError')
        self.assertIn('Profile not found', body)
        self.login(fake_client(self.log), password=self.no_password)      # works again
        self.assertFalse(self.path.with_name('.bsky_session.alerted').exists())
        with self.assertRaises(exceptions.BadRequestError):
            self.login(fake_client(self.log, session_errors=[error()]), password=self.no_password)
        self.assertEqual(len(self.mails), 2)

    def test_good_login_sends_no_mail(self):
        self.login(fake_client(self.log))
        self.path.write_text('saved')
        self.login(fake_client(self.log), password=self.no_password)
        self.assertEqual(self.mails, [])

    def test_mail_that_will_not_send_raises_nothing(self):
        # The real sender, pointed at a mailer that does not exist.
        real = B.ESTATE_MAIL
        B.ESTATE_MAIL = Path(self.dir.name) / 'no_such_mailer.py'
        try:
            B.send_alert('[bot health] test', 'body')       # must not raise
        finally:
            B.ESTATE_MAIL = real

    def no_password(self):
        raise AssertionError('password read')

    def test_first_login_uses_password_and_saves_privately(self):
        self.login(fake_client(self.log))
        self.assertEqual(self.log, [('password', 'h.test', 'pw')])
        self.assertEqual(self.path.read_text(), 'created-session')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ['.bsky_session'])

    def test_saved_session_reused_without_reading_the_password(self):
        self.path.write_text('saved')
        self.login(fake_client(self.log), password=self.no_password)
        self.assertEqual(self.log, [('session', 'saved')])

    def test_refreshed_session_is_saved(self):
        self.path.write_text('old')
        self.login(fake_client(self.log, refresh_to='refreshed'))
        self.assertEqual(self.path.read_text(), 'refreshed')

    def test_refused_session_falls_back_to_password_once(self):
        for error in (bad_request('ExpiredToken'), bad_request('InvalidToken'),
                      exceptions.UnauthorizedError(), ValueError()):
            self.path.write_text('revoked')
            self.log.clear()
            self.login(fake_client(self.log, session_errors=[error]))
            self.assertEqual(self.log, [('session', 'revoked'), ('password', 'h.test', 'pw')])
            self.assertEqual(self.path.read_text(), 'created-session')

    def test_other_refusal_raises_without_reading_the_password(self):
        # 8 December 2026: a handle marked invalid failed the profile lookup
        # after every login, and each run spent a password login on it.
        for error in (bad_request('InvalidRequest', 'Profile not found'),
                      exceptions.BadRequestError()):
            self.path.write_text('saved')
            self.log.clear()
            with self.assertRaises(exceptions.BadRequestError):
                self.login(fake_client(self.log, session_errors=[error]), password=self.no_password)
            self.assertEqual(self.log, [('session', 'saved')])
            self.assertEqual(self.path.read_text(), 'saved')

    def test_network_or_server_fault_never_spends_a_password_login(self):
        self.path.write_text('saved')
        faults = [exceptions.NetworkError(), exceptions.InvokeTimeoutError(),
                  exceptions.RequestException()]
        self.login(fake_client(self.log, session_errors=faults), password=self.no_password)
        self.assertEqual(self.log, [('session', 'saved')] * 4)

    def test_lasting_fault_raises_and_keeps_the_session(self):
        self.path.write_text('saved')
        faults = [exceptions.NetworkError() for _ in range(4)]
        with self.assertRaises(exceptions.NetworkError):
            self.login(fake_client(self.log, session_errors=faults), password=self.no_password)
        self.assertEqual(self.path.read_text(), 'saved')

    def test_fault_after_password_login_reuses_the_new_session(self):
        self.login(fake_client(self.log, profile_errors=[exceptions.NetworkError()]))
        self.assertEqual(self.log, [('password', 'h.test', 'pw'), ('session', 'created-session')])

    def test_refused_password_is_not_retried(self):
        error = exceptions.UnauthorizedError()
        with self.assertRaises(exceptions.UnauthorizedError):
            self.login(fake_client(self.log, password_errors=[error]))
        self.assertEqual(len(self.log), 1)

    def test_unwritable_session_file_still_logs_in(self):
        self.path = Path(self.dir.name) / 'missing' / '.bsky_session'
        self.login(fake_client(self.log))
        self.assertEqual(len(self.log), 1)

    def test_real_client_accepts_the_callback(self):
        # atproto keeps only plain functions: a bound method would vanish.
        from atproto import Client
        c = Client()
        B.login('h.test', lambda: 'pw', self.path, client_class=lambda: _stop_after_register(c))
        self.assertEqual(len(c._session_dispatcher._on_session_change_callbacks), 1)



class TestWiring(unittest.TestCase):
    """No script here logs in around the saved session."""

    def test_scripts_use_the_saved_session(self):
        for name in ['seoul_index_post.py', 'seoul_weather_post.py', 'seoul_index_methodology.py']:
            source = (Path(__file__).parent / name).read_text(encoding='utf-8')
            self.assertNotIn('.login(HANDLE', source.replace('bsky_session.login(HANDLE', ''), name)
            self.assertNotIn('.login(handle', source.replace('bsky_session.login(handle', ''), name)
            self.assertNotIn('Client()', source, name)


def bad_request(error, message=None):
    """A 400 shaped the way the real library raises one."""
    from atproto_client.models.common import XrpcError
    from atproto_client.request import Response
    return exceptions.BadRequestError(Response(
        success=False, status_code=400, content=XrpcError(error=error, message=message), headers={}))


def _stop_after_register(client):
    client.login = lambda *a, **k: None
    return client


if __name__ == '__main__':
    unittest.main()
