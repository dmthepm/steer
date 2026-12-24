"""Local verifier and setup regressions using the sanitized live hc get schema."""
import contextlib
import copy
import datetime as dt
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import desk_d
import hc_transport
import steer_cli
import steer_config
import steer_setup
import system_status
import webpush


requires_proc = unittest.skipUnless(
    desk_d._proc_uid_and_start(os.getpid()) is not None,
    "the real local verifier reads process identity from Linux /proc or macOS libproc",
)
requires_procfs_exe = unittest.skipUnless(
    hc_transport.PROC_BACKEND == "procfs" and desk_d._proc_uid_and_start(os.getpid()) is not None,
    "the multi-user executable check reads Linux /proc only",
)


class LocalDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))  # macOS: /var/folders is /private/var/folders
        self.install = self.root / 'install'
        self.install.mkdir()
        executable = self.install / 'claude'
        compiler = shutil.which('cc')
        if not compiler:
            self.skipTest('real verifier executable fixture requires a C compiler')
        subprocess.run([compiler, '-x', 'c', '-o', str(executable), '-'], input='#include <unistd.h>\nint main(void) { for (;;) pause(); }\n', text=True, check=True, capture_output=True)
        executable.chmod(0o700)
        self.proc = subprocess.Popen([str(executable)])
        self.addCleanup(self.stop_process)
        self.term = json.loads((Path(__file__).parent / 'fixtures/hc_get_local_agent.json').read_text())
        self.term['foreground']['pid'] = self.proc.pid
        cfg = copy.deepcopy(steer_config.DEFAULT_STARTER_CONFIG)
        cfg['runtime']['local_app_roots'] = {'claude': [str(self.install)]}
        self.cfg = steer_config.validate_config(cfg)
        self.transport = desk_d.HCTransport(single_user=True)
        # A multi-user install's executable check, as its scheduled wakes and rescues run it (local route).
        self.strict = desk_d.HCTransport(single_user=True, verify_local_exe=True, local_exe_prefixes={
            app: tuple(Path(p) for p in paths) for app, paths in self.cfg['runtime']['local_app_roots'].items()
        })

    def stop_process(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)

    def verify(self, term=None, transport=None, **kw):
        return (transport or self.transport)._verify_local_term(
            'ops-orchestrator', self.term if term is None else term, oldest_age_sec=0, **kw)

    @requires_procfs_exe
    def test_live_schema_aliases_with_real_executable_and_configured_root(self):
        for alias in ('claude-code', 'claude_code', 'claude'):
            with self.subTest(alias=alias):
                self.term['status']['app'] = alias
                binding, reason = self.verify(transport=self.strict)
                self.assertIsNotNone(binding, reason)
                self.assertEqual(binding[5], 'claude')
                self.assertEqual(binding[3], str(self.install / 'claude'))

    def test_shell_and_unknown_app_fail_closed(self):
        for app, fg in [('bash', 'bash'), ('python3', 'python3'), ('unknown', 'claude'), ('claude-code', 'sh'), ('claude-code', 'zsh'), ('claude-code', '-zsh'), ('claude-code', '')]:
            for transport in (self.transport, self.strict):
                with self.subTest(app=app, foreground=fg, checks_exe=transport.verify_local_exe):
                    term = copy.deepcopy(self.term)
                    term['status']['app'], term['foreground']['name'] = app, fg
                    binding, reason = self.verify(term, transport)
                    self.assertIsNone(binding)
                    self.assertEqual(reason[0], 'error')

    @requires_procfs_exe
    def test_untrusted_executable_fails_closed_on_a_multi_user_install(self):
        term = copy.deepcopy(self.term)
        term['foreground']['name'] = 'python3'  # any non-shell name passes a single-user install
        self.assertEqual(self.verify(term, self.strict)[1], ('error', 'unverified foreground=python3 for app=claude'))
        self.strict.local_exe_prefixes = {'claude': (self.root / 'untrusted',)}
        self.assertEqual(self.verify(transport=self.strict)[1][0], 'error')
        self.strict.local_exe_prefixes = {'claude': (self.root,)}
        # A shell/Python process cannot pass by claiming a supported name in hc JSON.
        self.term['foreground']['pid'] = os.getpid()
        self.assertIsNone(self.verify(transport=self.strict)[0])

    @requires_proc
    def test_busy_and_dry_verification_are_distinct(self):
        self.term['status']['state'] = 'working'
        self.assertEqual(self.verify()[1][0], 'busy')
        self.assertIsNotNone(self.verify(require_ready=False)[0])
        self.term['status']['app'] = 'bash'
        self.assertEqual(self.verify()[1][0], 'error')
        self.transport.local_apps = frozenset({'codex'})
        self.term['status']['app'] = 'claude-code'
        self.assertEqual(self.verify()[1][0], 'error')

    def test_invalid_local_apps_rejected(self):
        for apps in ('codex', ['bash'], ['python3'], ['claude-code'], ['unknown'], None):
            cfg = copy.deepcopy(steer_config.DEFAULT_STARTER_CONFIG)
            cfg['runtime']['local_apps'] = apps
            with self.subTest(apps=apps), self.assertRaises(ValueError):
                steer_config.validate_config(cfg)

    @requires_proc
    def test_doctor_uses_real_verifier_for_each_local_workspace(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['runtime']['single_user'] = True
        config = self.root / 'steer.config.json'
        config.write_text(json.dumps(cfg))
        config.chmod(0o600)
        def run(argv, **kwargs):
            term = copy.deepcopy(self.term)
            if 'get' in argv:
                term['name'] = argv[2]
                if argv[2].startswith('product'):
                    term['foreground']['name'] = 'bash'
                return SimpleNamespace(returncode=0, stdout=json.dumps(term))
            return SimpleNamespace(returncode=0, stdout='')
        env = steer_setup.Env(paths=steer_setup.Paths.default(home=self.root, state_dir=self.root), which=lambda n: '/bin/hc' if n == 'hc' else None, run=run)
        checks = {c['id']: c for c in steer_setup.phase_herdr(env)}
        self.assertEqual(checks['hc.ops']['status'], 'pass')
        self.assertEqual(checks['hc.product']['status'], 'fail')
        self.assertIn('unverified foreground=bash', checks['hc.product']['detail'])
        self.assertEqual(checks['hc.personal']['status'], 'pass')
        self.term['status']['state'] = 'offline'
        checks = {c['id']: c for c in steer_setup.phase_herdr(env)}
        self.assertEqual(checks['hc.ops']['status'], 'fail')
        self.assertEqual(checks['hc.ops']['detail'], 'agent is offline')

    def test_missing_terminal_normalized(self):
        with mock.patch('desk_d.subprocess.run', return_value=SimpleNamespace(returncode=1, stderr='not_found', stdout='')):
            self.assertEqual(self.transport._lookup_local_term('ops-orchestrator', {})[1], ('error', 'terminal not found'))
        self.assertIn("is not running", system_status._held_delivery_reason('held', 'not_found', 3))

    @requires_proc
    def test_verification_errors_reach_held_but_busy_does_not_burn_attempts(self):
        now = [desk_d.utc_now()]
        d = desk_d.DeskDaemon(self.root / 'desk.db', transport=self.transport, now_fn=lambda: now[0])
        self.addCleanup(d.close)
        with d.conn:
            d.conn.execute("INSERT INTO deliveries(owner,target_agent,prompt_text,status,created_at) VALUES (?,?,?,'queued',?)", ('ops', 'ops-orchestrator', 'Test delivery', desk_d.iso_utc(now[0])))
        self.term['status']['state'] = 'working'
        with mock.patch.object(self.transport, '_lookup_local_term', return_value=(self.term, ('ok', ''))):
            d.drain_deliveries()
            self.assertEqual(d.conn.execute('SELECT attempts FROM deliveries').fetchone()[0], 0)
            self.term['status']['app'] = 'bash'
            for _ in range(desk_d.MAX_DELIVERY_ATTEMPTS):
                now[0] += dt.timedelta(seconds=desk_d.RETRY_BACKOFF_SECONDS + 1)
                d.drain_deliveries()
        row = d.conn.execute('SELECT status, attempts, last_error FROM deliveries').fetchone()
        self.assertEqual(row[0], 'held')
        self.assertEqual(row[1], desk_d.MAX_DELIVERY_ATTEMPTS)
        self.assertIn('unverified agent app=bash', row[2])

    def test_owner_hints_follow_transport_mode(self):
        d = desk_d.DeskDaemon(self.root / 'desk.db', transport=self.transport)
        self.addCleanup(d.close)
        card = d.create_item(owner='product', target_agent='product-orchestrator', kind='action', subject='Test', body='Check progress')
        d.decide_item(card['code'], 'note', note='Check progress')
        prompt = d.conn.execute('SELECT prompt_text FROM deliveries').fetchone()[0]
        self.assertEqual(prompt.count('--owner product'), 4)
        self.assertIn(f"steer notice --parent {card['code']} --send --owner product", prompt)
        self.assertIn('max 140 chars', prompt)
        self.transport.single_user = False
        self.assertNotIn('--owner', d._reply_hint(card['code'], 'product'))
        self.assertNotIn('--owner', d._reply_hint(card['code'], desk_d.LOCAL_OWNER))


class PushAndRouterTests(unittest.TestCase):
    def test_public_contact_validation(self):
        for contact in ('mailto:ops@example.com', 'https://example.com/contact'):
            self.assertEqual(steer_config.validate_vapid_contact(contact), contact)
        invalid = ['mailto:steer@localhost', 'https://example.local', 'https://example.invalid', 'https://localhost', 'mailto:bad', 'https://example.com\nsecret', 'https://example.com/\x00', 'https://example.com/<contact>']
        invalid.extend('mailto:ops@' + 'example.' + suffix for suffix in ('local', 'invalid'))
        for contact in invalid:
            with self.subTest(contact=contact), self.assertRaises(ValueError):
                steer_config.validate_vapid_contact(contact)
        steer_cli.build_parser().parse_args(['doctor', '--test-push'])
        steer_cli.build_parser().parse_args(['init', '--vapid-contact', 'mailto:ops@example.com'])

    def test_vapid_subject_sync_preserves_keys_and_ordinary_read_is_non_mutating(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'vapid.json'
            path.write_text(json.dumps({'private_pem': 'fixture', 'public_b64u': 'fixture', 'subject': 'mailto:steer@localhost'}))
            path.chmod(0o600)
            # Explicit repair updates subject atomically while preserving existing keys.
            repaired = webpush.ensure_vapid_keys(path, subject='mailto:ops@example.com', sync_subject=True)
            self.assertEqual(repaired['subject'], 'mailto:ops@example.com')
            self.assertEqual(json.loads(path.read_text()), repaired)
            self.assertEqual(repaired['private_pem'], 'fixture')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            before_bytes = path.read_bytes()
            before_ino = path.stat().st_ino
            # Ordinary read in a long-lived process with stale cached localhost config must NOT overwrite vapid.json.
            stale_cfg = {'mail_subject': 'mailto:steer@localhost'}
            with mock.patch('steer_config.get_config', return_value=stale_cfg):
                loaded = webpush.ensure_vapid_keys(path)
            self.assertEqual(loaded['subject'], 'mailto:ops@example.com')
            self.assertEqual(path.read_bytes(), before_bytes)
            self.assertEqual(path.stat().st_ino, before_ino)

    def test_safe_push_reasons_never_echo_tokens_or_response_text(self):
        reason = webpush.safe_push_detail('403 {"reason":"BadJwtToken", "token":"secret-auth-value", "url":"https://example.com/private"}')
        self.assertEqual(reason, '403 BadJwtToken')
        self.assertNotIn('secret', webpush.safe_push_detail('secret-auth-value'))

    def test_default_router_and_failure_logging(self):
        payload = {'text': 'Check the queue'}
        with mock.patch.dict(os.environ, {'DESK_ROUTER_CMD': ''}):
            self.assertEqual(desk_d.default_cli_brain_dump_router(payload), [{'action': 'route', 'owner': desk_d.LOCAL_OWNER, 'text': payload['text']}])
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {'DESK_ROUTER_CMD': 'exit 7'}), contextlib.redirect_stderr(stderr):
            routes = desk_d.default_cli_brain_dump_router(payload)
        self.assertEqual(routes[0]['action'], 'clarify')
        self.assertIn('exit code 7', stderr.getvalue())
        self.assertNotIn(payload['text'], stderr.getvalue())

    def test_phone_diagnostics_and_test_push_print_only_safe_status(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = copy.deepcopy(steer_config.DEFAULT_STARTER_CONFIG)
            cfg['mail_subject'] = 'mailto:ops@example.com'
            config = root / 'steer.config.json'
            config.write_text(json.dumps(cfg))
            config.chmod(0o600)
            vapid = root / 'vapid.json'
            vapid.write_text(json.dumps({'private_pem': 'private-fixture', 'public_b64u': 'fixture', 'subject': 'mailto:steer@localhost'}))
            vapid.chmod(0o600)
            env = steer_setup.Env(paths=steer_setup.Paths.default(home=root, state_dir=root))
            d = desk_d.DeskDaemon(root / 'desk.db')
            try:
                webpush.ensure_push_table(d.conn)
                webpush.save_subscription(d.conn, 'https://example.com/push', 'public-fixture', 'auth-fixture', desk_d.iso_utc())
                with d.conn:
                    d.conn.execute("INSERT INTO push_deliveries(event_key,code,endpoint,title,body,state,created_at,last_error) VALUES ('test','','https://example.com/push','Test','Test','failed',1,?)", ('403 BadJwtToken auth-fixture',))
                checks = {c['id']: c for c in steer_setup.phase_phone(env)}
                self.assertEqual(checks['push.contact']['status'], 'fail')
                self.assertIn('1970-01-01', checks['push.last_failure']['detail'])
                self.assertIn('403 BadJwtToken', checks['push.last_failure']['detail'])
                self.assertNotIn('auth-fixture', str(checks))
                # Present vapid.json with explicit JSON subject:null must fail closed, never look absent.
                vapid.write_text(json.dumps({'private_pem': 'private-fixture', 'public_b64u': 'fixture', 'subject': None}))
                vapid.chmod(0o600)
                null_checks = {c['id']: c for c in steer_setup.phase_phone(env)}
                self.assertEqual(null_checks['push.contact']['status'], 'fail')
                # Explicit init repair updates vapid.json subject without rotating keys.
                init_args = steer_cli.build_parser().parse_args(['init', '--vapid-contact', 'mailto:ops@example.com'])
                steer_setup.run_init(init_args, env)
                self.assertEqual(json.loads(vapid.read_text())['subject'], 'mailto:ops@example.com')
                # Even with a stale cached localhost config in memory, ordinary test_push/load stays non-mutating and uses repaired subject.
                stale_cfg = dict(cfg, mail_subject='mailto:steer@localhost')
                with mock.patch('steer_config.get_config', return_value=stale_cfg), \
                     mock.patch('webpush.send_push', return_value=(403, 'BadJwtToken private-fixture auth-fixture')) as send:
                    result = steer_setup.test_push(env, stale_cfg)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(result[0]['detail'], 'HTTP 403: BadJwtToken')
                self.assertEqual(result[0]['status'], 'fail')
                self.assertEqual(send.call_args.args[2]['subject'], 'mailto:ops@example.com')
                self.assertEqual(json.loads(vapid.read_text())['subject'], 'mailto:ops@example.com')
            finally:
                d.close()

    def test_default_auto_dump_is_durably_queued_for_primary(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {'DESK_ROUTER_CMD': ''}):
            d = desk_d.DeskDaemon(Path(td) / 'desk.db')
            try:
                d.submit_pwa_dump(text='Check the build results')
                row = d.conn.execute('SELECT owner,status,prompt_text FROM deliveries').fetchone()
                self.assertIsNotNone(row)
                self.assertEqual((row['owner'], row['status']), (desk_d.LOCAL_OWNER, 'queued'))
                self.assertIn('Check the build results', row['prompt_text'])
            finally:
                d.close()
