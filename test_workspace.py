"""Offline setup and workspace separation checks."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import configure
from workspace import validate_origin


class SetupTests(unittest.TestCase):
    def test_accepts_only_amp_origins(self):
        self.assertEqual(validate_origin('https://Team-1.ampcode.app/'), 'https://team-1.ampcode.app')
        self.assertEqual(validate_origin('https://ampcode.com'), 'https://ampcode.com')
        for url in ('http://ampcode.com', 'https://ampcode.com.invalid', 'https://a.ampcode.app/path',
                    'https://user@ampcode.com', 'https://ampcode.com?token=value', ''):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_origin(url)

    def test_catalogue_uses_selected_origin_and_filters_unavailable_models(self):
        reply = {'models': [{'id': 'demo/yes', 'available': True}, {'id': 'demo/no', 'available': False}]}
        with patch('configure.find_cli', return_value='amp.exe'), patch('builtins.input', return_value='y'), \
                patch('configure.subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(reply))) as run:
            self.assertEqual(configure.available_models('https://demo.ampcode.app'), {'demo/yes'})
            self.assertEqual(run.call_args.args[0], ['amp.exe', 'models', '--json'])
            self.assertEqual(run.call_args.kwargs['env']['AMP_URL'], 'https://demo.ampcode.app')

    def test_setup_keeps_model_choices_per_workspace_without_live_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            answers = ['https://one.ampcode.app', 'n', 'y', 'invalid', 'demo/first', *([''] * 6),
                       'https://two.ampcode.app', 'n', 'n', 'https://one.ampcode.app', 'n', 'n']
            with patch.object(configure, 'HOME', home), patch.object(configure, 'ORIGIN_FILE', home / 'workspace.txt'), \
                    patch('configure.find_cli', return_value='amp.exe'), patch('builtins.input', side_effect=answers), \
                    patch('builtins.print'), patch('configure.subprocess.run') as run:
                for _ in range(3):
                    configure.configure()
                run.assert_not_called()
            first = json.loads((home / 'one.ampcode.app' / 'models.json').read_text())
            second = json.loads((home / 'two.ampcode.app' / 'models.json').read_text())
            self.assertEqual(first['models']['analyst'], 'demo/first')
            self.assertNotEqual(second['models']['analyst'], 'demo/first')
            self.assertNotIn('prompt', first)
            self.assertEqual((home / 'workspace.txt').read_text(), 'https://one.ampcode.app')
